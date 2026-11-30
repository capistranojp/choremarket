"""Provider calendar: which days a provider is free, shown to clients next to the bookings that already fill their time."""
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from bookings.models import Booking
from notifications.models import Notification
from notifications.service import notify

from .models import Availability, User

SG = ZoneInfo("Asia/Singapore")  # same clock as the Philippines
BUSY = (Booking.Status.CONFIRMED, Booking.Status.IN_PROGRESS)  # a pending request does not fill a day until the provider accepts it


def monday(d):
    return d - timedelta(days=d.weekday())


def days(provider, first, count):
    """One dict per day: state is booked, free, off (not available) or unset (the provider has not said yet)."""
    last = first + timedelta(days=count)
    rows = {a.day: a for a in provider.availability.filter(day__gte=first, day__lt=last)}
    busy = {}
    start = timezone.make_aware(datetime.combine(first, time.min))
    for b in Booking.objects.filter(provider=provider, status__in=BUSY, start__gte=start, start__lt=start + timedelta(days=count)):
        s, e = timezone.localtime(b.start), timezone.localtime(b.end)
        busy.setdefault(s.date(), []).append(f"{s:%-I:%M %p}–{e:%-I:%M %p}")
    out = []
    for i in range(count):
        d = first + timedelta(days=i)
        row = rows.get(d)
        state = "booked" if d in busy else "unset" if row is None else "free" if row.free else "off"
        out.append({"day": d, "state": state, "busy": busy.get(d, []), "reason": row.reason if row else "", "free": row.free if row else None})
    return out


def week_confirmed(provider, week):
    """True when every day of this week that is not already over has been set."""
    first = max(week, timezone.localdate())
    return first > week + timedelta(days=6) or provider.availability.filter(day__range=(first, week + timedelta(days=6))).count() == (week + timedelta(days=6) - first).days + 1


def _parse(text, fallback):
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return fallback


@login_required
def calendar(request):
    if not request.user.is_provider:
        raise PermissionDenied
    today = timezone.localdate()
    this_week = monday(today)
    week = min(max(monday(_parse(request.GET.get("week"), this_week)), this_week), this_week + timedelta(weeks=8))
    shown = days(request.user, week, 7)
    errors = {}
    if request.method == "POST":
        plan = []
        for d in shown:
            if d["day"] < today:
                continue
            key = d["day"].isoformat()
            free = request.POST.get(f"day-{key}") == "free"
            reason = request.POST.get(f"reason-{key}", "").strip()[:200]
            changed = d["free"] is not None and d["free"] != free
            hits_booking = not free and d["state"] == "booked"
            if (changed or hits_booking) and not reason:
                errors[key] = "Say why this changed." if changed else "This day has a booking. Say why you are not available."
            d["post_free"], d["post_reason"] = free, reason
            plan.append((d, free, reason, changed or hits_booking))
        if errors:
            messages.error(request, "Add a reason for the days marked in red.")
        else:
            with transaction.atomic():
                for d, free, reason, notable in plan:
                    Availability.objects.update_or_create(provider=request.user, day=d["day"], defaults={"free": free, "reason": reason if notable else ""})
                    if not free and d["state"] == "booked":
                        for b in Booking.objects.filter(provider=request.user, status__in=BUSY, start__date=d["day"]).select_related("client"):
                            notify(b.client, f"{request.user.get_full_name() or request.user.username} changed their availability on {d['day']:%a, %-d %b}. Reason: {reason}. Open My bookings to message them or cancel.", reverse("bookings:mine"))
            messages.success(request, "Calendar saved. Clients can see it now.")
            return redirect(f"{reverse('calendar')}?week={week.isoformat()}")
    for d in shown:
        key = d["day"].isoformat()
        d["past"] = d["day"] < today
        d["error"] = errors.get(key, "")
        d.setdefault("post_free", d["free"] if d["free"] is not None else d["day"].weekday() < 5)  # a new week starts as Monday to Friday free
        d.setdefault("post_reason", "")
    nxt = week + timedelta(weeks=1)
    return render(request, "accounts/calendar.html", {"shown": shown, "week": week, "prev": week - timedelta(weeks=1) if week > this_week else None, "next": nxt if nxt <= this_week + timedelta(weeks=8) else None,
                                                      "confirmed": week_confirmed(request.user, week), "is_current": week == this_week})


def remind_providers():
    """Once per day, from the first cron run after midnight (Asia/Singapore): ask every approved provider to check the calendar. Safe to call often."""
    now = timezone.now().astimezone(SG)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    url = reverse("calendar")
    sent = 0
    for p in User.objects.filter(role="provider", is_active=True, provider_profile__approved=True):
        if Notification.objects.filter(user=p, url=url, created__gte=start).exists():
            continue
        today = now.date()
        if not week_confirmed(p, monday(today)):
            text = "Required: set which days you are free this week so clients can book you."
        else:
            text = "Good morning! Anything changed for today? Updating your calendar is optional."
        notify(p, text, url)
        sent += 1
    return sent
