"""Staff reports: summary and record lists as CSV, Excel or PDF. No phone numbers, emails, addresses or ID photos are exported."""
import csv
import io
from datetime import date, datetime, time, timedelta

from django.conf import settings
from django.contrib.admin.views.decorators import staff_member_required
from django.core.mail import send_mail
from django.db.models import Count, Sum
from django.db.models.functions import TruncMonth
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.utils import timezone

from bookings.models import Booking, Dispute, SafetyReport
from payments.models import LedgerEntry

from . import audit
from .models import AuditEntry, User


def _range(request):
    """?from=YYYY-MM-DD&to=YYYY-MM-DD, default the last 30 days. Returns aware datetimes (end is exclusive)."""
    def parse(key, fallback):
        try:
            return date.fromisoformat(request.GET.get(key, ""))
        except ValueError:
            return fallback
    today = timezone.localdate()
    a, b = parse("from", today - timedelta(days=30)), parse("to", today)
    a, b = min(a, b), max(a, b)
    mk = lambda d: timezone.make_aware(datetime.combine(d, time.min))
    return a, b, mk(a), mk(b + timedelta(days=1))


def _when(dt):
    return timezone.localtime(dt).strftime("%Y-%m-%d %H:%M") if dt else ""


def summary(a, b, t0, t1):
    bookings = Booking.objects.filter(created__gte=t0, created__lt=t1)
    rows = [("New users", User.objects.filter(date_joined__gte=t0, date_joined__lt=t1).count()), ("Bookings made", bookings.count())]
    rows += [(f"Bookings · {label}", n) for status, label in Booking.Status.choices if (n := bookings.filter(status=status).count())]
    ledger = LedgerEntry.objects.filter(created__gte=t0, created__lt=t1)
    rows += [("Money paid to providers (₱)", ledger.filter(kind="release").aggregate(t=Sum("amount"))["t"] or 0),
             ("Platform fees earned (₱)", -(ledger.filter(kind="commission").aggregate(t=Sum("amount"))["t"] or 0)),
             ("Disputes opened", Dispute.objects.filter(created__gte=t0, created__lt=t1).count()),
             ("Safety reports", SafetyReport.objects.filter(created__gte=t0, created__lt=t1).count())]
    return ["Measure", "Value"], rows


def bookings_rows(a, b, t0, t1):
    q = Booking.objects.filter(created__gte=t0, created__lt=t1).select_related("client", "provider").order_by("created")
    return (["Reference", "Created", "Job", "Client", "Provider", "Start", "Price (₱)", "Status"],
            [(x.reference, _when(x.created), x.title, x.client.username, x.provider.username, _when(x.start), x.price, x.get_status_display()) for x in q])


def payments_rows(a, b, t0, t1):
    q = LedgerEntry.objects.filter(created__gte=t0, created__lt=t1).select_related("user", "booking").order_by("created")
    return (["When", "User", "Type", "Amount (₱)", "Booking"], [(_when(x.created), x.user.username, x.get_kind_display(), x.amount, x.booking.reference if x.booking else "") for x in q])


def users_rows(a, b, t0, t1):
    q = User.objects.filter(date_joined__gte=t0, date_joined__lt=t1).order_by("date_joined")
    return (["Joined", "Username", "Role", "Active", "Phone verified", "Email verified"],
            [(_when(u.date_joined), u.username, "Staff" if u.is_staff else u.get_role_display(), "yes" if u.is_active else "no", "yes" if u.phone_verified else "no", "yes" if u.email_verified else "no") for u in q])


def disputes_rows(a, b, t0, t1):
    q = Dispute.objects.filter(created__gte=t0, created__lt=t1).select_related("booking", "opened_by").order_by("created")
    return (["Opened", "Booking", "Opened by", "Outcome"], [(_when(x.created), x.booking.reference, x.opened_by.username, x.get_outcome_display() if x.outcome else "Open") for x in q])


def safety_rows(a, b, t0, t1):
    q = SafetyReport.objects.filter(created__gte=t0, created__lt=t1).select_related("booking", "reporter").order_by("created")
    return (["When", "Booking", "Reporter", "Type", "Handled"], [(_when(x.created), x.booking.reference, x.reporter.username, x.get_category_display(), _when(x.handled_at) or "Open") for x in q])


DATASETS = {
    "summary": ("Summary", "Counts and money for the period", summary),
    "bookings": ("Bookings", "Every booking made in the period", bookings_rows),
    "payments": ("Payments", "Wallet ledger entries", payments_rows),
    "users": ("Users", "Sign-ups (no contact details)", users_rows),
    "disputes": ("Disputes", "Disputes opened and their outcome", disputes_rows),
    "safety": ("Safety reports", "Who reported, what type, handled or open", safety_rows),
}


def _safe(v):
    """A spreadsheet runs text that starts with = + - @ as a formula, so those get a leading apostrophe."""
    return "'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else v


def _csv(title, head, rows):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(head)
    w.writerows([[_safe(c) for c in r] for r in rows])
    return out.getvalue().encode("utf-8-sig"), "text/csv"  # BOM so Excel reads ₱ correctly


def _xlsx(title, head, rows):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    ws.append(head)
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append([_safe(c) if not hasattr(c, "quantize") else float(c) for c in r])
    for i, col in enumerate(ws.columns, 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = min(40, max(len(str(c.value or "")) for c in col) + 2)
    ws.freeze_panes = "A2"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _pdf(title, head, rows, subtitle=""):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=landscape(A4), leftMargin=28, rightMargin=28, topMargin=28, bottomMargin=28, title=title)
    st = getSampleStyleSheet()
    cell = st["BodyText"]
    cell.fontSize, cell.leading = 8, 10
    # The built-in PDF fonts have no peso sign, so money columns say PHP.
    data = [[Paragraph(f"<b>{h}</b>".replace("₱", "PHP"), cell) for h in head]] + [[Paragraph(str(c).replace("₱", "PHP").replace("&", "&amp;").replace("<", "&lt;"), cell) for c in r] for r in rows[:2000]]
    t = Table(data, repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#DBEAFE")), ("GRID", (0, 0), (-1, -1), .25, colors.HexColor("#CBD5E1")), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")])]))
    story = [Paragraph(title, st["Title"]), Paragraph(subtitle, st["Normal"]), Spacer(1, 10), t]
    if len(rows) > 2000:
        story.append(Paragraph(f"Showing the first 2000 of {len(rows)} rows. Download the CSV or Excel file for all of them.", st["Normal"]))
    doc.build(story)
    return out.getvalue(), "application/pdf"


FORMATS = {"csv": _csv, "xlsx": _xlsx, "pdf": _pdf}


@staff_member_required
def index(request):
    a, b, t0, t1 = _range(request)
    ctx = {"a": a, "b": b, "datasets": [(k, v[0], v[1]) for k, v in DATASETS.items()], "query": f"from={a}&to={b}"}
    ctx["head"], ctx["rows"] = summary(a, b, t0, t1)
    return render(request, "accounts/reports.html", ctx)


@staff_member_required
def download(request, dataset, fmt):
    if dataset not in DATASETS or fmt not in FORMATS:
        raise Http404
    a, b, t0, t1 = _range(request)
    title, _, fn = DATASETS[dataset]
    head, rows = fn(a, b, t0, t1)
    label = f"{a} to {b}"
    if fmt == "pdf":
        body, ctype = _pdf(f"Extra Hand · {title}", head, rows, f"{label} · {len(rows)} rows · made {timezone.localtime():%Y-%m-%d %H:%M}")
    else:
        body, ctype = FORMATS[fmt](title, head, rows)
    audit.log(request.user, "report.export", f"{title} ({fmt})", label)
    resp = HttpResponse(body, content_type=ctype)
    resp["Content-Disposition"] = f'attachment; filename="extra-hand-{dataset}-{a}-{b}.{fmt}"'
    return resp


def send_monthly():
    """Emails last month's summary to every active staff member with an email address, once per month.
    Called by the hourly cron hit; the audit log entry for the month is what stops a second send. Returns the number of emails sent."""
    today = timezone.localdate()
    last = today.replace(day=1) - timedelta(days=1)
    first = last.replace(day=1)
    month = f"{first:%Y-%m}"
    if AuditEntry.objects.filter(action="report.monthly", target=month).exists():
        return 0
    a, b = first, last
    t0 = timezone.make_aware(datetime.combine(a, time.min))
    t1 = timezone.make_aware(datetime.combine(b + timedelta(days=1), time.min))
    _, rows = summary(a, b, t0, t1)
    text = f"{settings.SITE_NAME} summary for {first:%B %Y}\n\n" + "\n".join(f"{k}: {v}" for k, v in rows)
    text += f"\n\nFull reports (CSV, Excel, PDF): {settings.SITE_URL}/accounts/reports/?from={a}&to={b}\n"
    emails = list(User.objects.filter(is_staff=True, is_active=True).exclude(email="").values_list("email", flat=True))
    if emails:
        send_mail(f"{settings.SITE_NAME}: {first:%B %Y} summary", text, None, emails, fail_silently=True)
    audit.log(None, "report.monthly", month, f"emailed {len(emails)} staff")
    return len(emails)


def monthly_trend(months=6):
    """Bookings made, provider earnings and platform fees for each of the last `months` calendar months (oldest first), with bar heights in percent."""
    today = timezone.localdate()
    y, m = today.year, today.month
    keys = []
    for _ in range(months):
        keys.append((y, m))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    keys.reverse()
    start = timezone.make_aware(datetime(keys[0][0], keys[0][1], 1))
    by_month = lambda qs, f, **agg: {(r["m"].year, r["m"].month): r["v"] or 0 for r in qs.filter(**{f + "__gte": start}).annotate(m=TruncMonth(f)).values("m").annotate(v=agg.get("v", Count("pk")))}
    made = by_month(Booking.objects.all(), "created")
    earned = by_month(LedgerEntry.objects.filter(kind="release"), "created", v=Sum("amount"))
    fees = {k: -v for k, v in by_month(LedgerEntry.objects.filter(kind="commission"), "created", v=Sum("amount")).items()}
    rows = [{"label": date(y, m, 1).strftime("%b"), "year": y, "bookings": made.get((y, m), 0), "earned": earned.get((y, m), 0), "fees": fees.get((y, m), 0)} for y, m in keys]
    for field in ("bookings", "fees"):
        top = max((r[field] for r in rows), default=0) or 1
        for r in rows:
            r[field + "_pct"] = round(100 * r[field] / top)
    return rows
