import logging
from datetime import timedelta

from django.contrib.admin.views.decorators import staff_member_required
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordResetForm
from django.conf import settings
from django.utils.html import format_html
from django.db import transaction
from django.db.models import Count, Q, Sum
import json

from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from bookings.models import Booking, Dispute, JobPost, SafetyReport
from catalog.models import Category
from config.pagination import paginate
from payments import ledger
from payments.models import LedgerEntry, Payout
from notifications.service import notify

from . import audit, emailcheck, phone, privacy, throttle, twofa
from .reports import monthly_trend
from .forms import ProfileForm, SignupForm
from .models import AuditEntry, ProfilePost, ProviderProfile, StaffDevice, User


TOO_MANY = "Too many attempts. Please wait a while and try again."


class ThrottledLogin(auth_views.LoginView):
    """Counts failed logins per username and per IP address, so a password cannot be guessed at speed."""

    template_name = "accounts/login.html"

    def keys(self):
        return [(f"login:ip:{throttle.client_ip(self.request)}", 20), (f"login:user:{self.request.POST.get('username', '').strip().lower()[:80]}", 5)]

    def post(self, request, *args, **kwargs):
        if any(throttle.blocked(k, limit) for k, limit in self.keys()):
            messages.error(request, TOO_MANY)
            return self.render_to_response(self.get_context_data(form=self.form_class(request)))
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        for k, _ in self.keys():
            throttle.record(k, 15 * throttle.MINUTE)
        return super().form_invalid(form)


class VerifiedEmailResetForm(PasswordResetForm):
    def get_users(self, email):
        return (u for u in super().get_users(email) if u.email_verified)  # a typo'd or unconfirmed address never receives a reset link


class ThrottledReset(auth_views.PasswordResetView):
    """Emails a reset link. Limited per IP address so it can't be used to flood someone's inbox; unknown addresses get the same answer as known ones."""

    template_name = "accounts/password_reset_form.html"
    form_class = VerifiedEmailResetForm
    email_template_name = "accounts/password_reset_email.txt"
    subject_template_name = "accounts/password_reset_subject.txt"
    success_url = reverse_lazy("password_reset_done")

    def post(self, request, *args, **kwargs):
        key = f"reset:{throttle.client_ip(request)}"
        if throttle.blocked(key, 5):
            messages.error(request, TOO_MANY)
            return self.render_to_response(self.get_context_data(form=self.form_class()))
        throttle.record(key, throttle.HOUR)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        self.extra_email_context = {"site_url": settings.SITE_URL, "site_name": settings.SITE_NAME}
        return super().form_valid(form)


def signup(request):
    if request.method == "POST":
        key = f"signup:{throttle.client_ip(request)}"
        if throttle.blocked(key, 10):
            messages.error(request, TOO_MANY)
            return render(request, "accounts/signup.html", {"form": SignupForm()})
        throttle.record(key, throttle.HOUR)
    form = SignupForm(request.POST or None)
    if form.is_valid():
        user = form.save()
        login(request, user)
        _demo_link(request, emailcheck.send_link(user))
        messages.info(request, f"We sent a confirmation link to {user.email}. Confirming it lets you recover your account and ask for payouts.")
        return redirect("verify_phone")
    return render(request, "accounts/signup.html", {"form": form})


def verify_email(request, token):
    user = emailcheck.confirm(token)
    if user:
        messages.success(request, "Email confirmed. Thank you!")
    else:
        messages.error(request, "That link doesn't work any more. Sign in and press Send again on your profile.")
    return redirect("profile" if request.user.is_authenticated else "login")


@login_required
@require_POST
def send_email_link(request):
    user = request.user
    if not user.email:
        messages.error(request, "Add your email address first.")
    elif user.email_verified:
        messages.info(request, "Your email is already confirmed.")
    elif throttle.blocked(f"email:{user.pk}", 5):
        messages.error(request, "You have asked for too many emails. Try again in an hour.")
    else:
        throttle.record(f"email:{user.pk}", throttle.HOUR)
        _demo_link(request, emailcheck.send_link(user))
        messages.success(request, f"We sent a link to {user.email}.")
    return redirect(request.POST.get("next") if url_has_allowed_host_and_scheme(request.POST.get("next", ""), {request.get_host()}) else "profile")


def _demo_link(request, link):
    if settings.DEMO_MODE and not settings.EMAIL_LIVE:
        messages.info(request, format_html('Demo mode: <a href="{}">confirm your email</a> (no real email is sent).', link))


def _try_send(user):
    """True if sent, False if sent too recently, None if the SMS or email provider failed (logged; the person may ask again)."""
    try:
        return phone.send_code(user)
    except Exception:  # any provider failure: never show the person a server error for this
        logging.getLogger(__name__).exception("Verification code send failed")
        return None


@login_required
def verify_phone(request):
    user = request.user
    if settings.CODE_CHANNEL == "app" and not user.phone_verified:
        return _verify_with_app(request)
    if request.method == "POST" and not user.phone_verified:
        if "send" in request.POST:
            if settings.CODE_CHANNEL == "email" and not user.email:
                messages.error(request, "Add your email address on your profile first.")
            elif not user.phone:
                messages.error(request, "Add your phone number on your profile first.")
            elif throttle.blocked(f"sms:{user.pk}", 5):
                messages.error(request, "You have asked for too many codes. Try again in an hour.")
            elif (sent := _try_send(user)) is None:
                messages.error(request, "We couldn't send the code right now. Please try again in a minute.")
            elif sent:
                throttle.record(f"sms:{user.pk}", throttle.HOUR)
                messages.success(request, f"We emailed a code to {user.email}." if settings.CODE_CHANNEL == "email" else f"We texted a code to {user.phone}.")
                if settings.DEMO_MODE and not (settings.CODE_CHANNEL == "email" and settings.EMAIL_LIVE):
                    messages.info(request, f"Demo mode: your code is {user.demo_code}.")
            else:
                messages.error(request, "A code was just sent. Please wait a minute before asking for another.")
        else:
            problem = phone.check_code(user, request.POST.get("code"))
            if problem:
                messages.error(request, problem)
            else:
                messages.success(request, "Phone verified. You can now book and accept jobs.")
                return redirect("bookings:mine")
        return redirect("verify_phone")
    return render(request, "accounts/verify_phone.html")


def _verify_with_app(request):
    """CODE_CHANNEL=app: the person adds a secret to an authenticator app (Google Authenticator) and types the code it shows. Needs no email or SMS service."""
    user = request.user
    device = StaffDevice.objects.filter(user=user).first() or StaffDevice.objects.create(user=user, secret=twofa.new_secret())
    if request.method == "POST":
        key = f"2fa:{user.pk}"
        if throttle.blocked(key, 5):
            messages.error(request, TOO_MANY)
        elif not user.phone:
            messages.error(request, "Add your phone number on your profile first.")
        elif twofa.check(device, request.POST.get("code")):
            if problem := phone.mark_verified(user):
                messages.error(request, problem)
            else:
                device.confirmed = True
                device.save(update_fields=["confirmed"])
                messages.success(request, "Account verified. You can now book and accept jobs.")
                return redirect("bookings:mine")
        else:
            throttle.record(key, 15 * throttle.MINUTE)
            messages.error(request, "That code is not right.")
        return redirect("verify_phone")
    secret = " ".join(device.secret[i : i + 4] for i in range(0, 32, 4))
    return render(request, "accounts/verify_phone.html", {"app_secret": secret, "app_uri": twofa.uri(user, device.secret)})


@staff_member_required
def staff_2fa(request):
    """First visit: show a new secret to add to an authenticator app and confirm it. Later visits: ask for the current code."""
    device = StaffDevice.objects.filter(user=request.user).first()
    if device is None or not device.confirmed:
        device = device or StaffDevice.objects.create(user=request.user, secret=twofa.new_secret())
        setup = True
    else:
        setup = False
    if request.method == "POST":
        key = f"2fa:{request.user.pk}"
        if throttle.blocked(key, 5):
            messages.error(request, TOO_MANY)
        elif twofa.check(device, request.POST.get("code")):
            if not device.confirmed:
                audit.log(request.user, "2fa.enrolled", request.user.username)
            device.confirmed = True
            device.save(update_fields=["confirmed"])
            twofa.mark_verified(request)
            nxt = request.GET.get("next", "")
            return redirect(nxt if url_has_allowed_host_and_scheme(nxt, {request.get_host()}) else "admin_dashboard")
        else:
            throttle.record(key, 15 * throttle.MINUTE)
            messages.error(request, "That code is not right.")
    ctx = {"setup": setup}
    if setup:
        ctx.update(secret=" ".join(device.secret[i : i + 4] for i in range(0, 32, 4)), uri=twofa.uri(request.user, device.secret))
    return render(request, "accounts/staff_2fa.html", ctx)


@staff_member_required
def admin_dashboard(request):
    pending = ProviderProfile.objects.filter(approved=False, user__is_active=True).select_related("user")
    categories = Category.objects.filter(custom=False).annotate(n=Count("services__packages__bookings")).order_by("-n")
    top = max((c.n for c in categories), default=0) or 1
    stats = {
        "users": User.objects.count(),
        "pending": pending.count(),
        "bookings": Booking.objects.count(),
        "volume": LedgerEntry.objects.filter(kind__in=("release", "fee", "commission")).aggregate(t=Sum("amount"))["t"] or 0,
        "fees": -(LedgerEntry.objects.filter(kind="commission").aggregate(t=Sum("amount"))["t"] or 0),
    }
    since = timezone.now() - timedelta(days=90)
    repeat = (User.objects.filter(role="provider", jobs__dispute__outcome="refund", jobs__dispute__resolved_at__gte=since)
              .annotate(n=Count("jobs", distinct=True)).filter(n__gte=2).order_by("-n"))
    safety = SafetyReport.objects.filter(handled_at__isnull=True).select_related("booking__client", "booking__provider", "reporter")
    repeat_blocked = (AuditEntry.objects.filter(action="post.blocked", created__gte=timezone.now() - timedelta(days=7), actor__isnull=False)
                      .values("actor", "actor__username").annotate(n=Count("pk")).filter(n__gte=3).order_by("-n"))
    payouts = Payout.objects.filter(status="requested").select_related("provider").order_by("created")
    reported = ProfilePost.objects.filter(reports__isnull=False).distinct().select_related("user").prefetch_related("reports__reporter")
    return render(request, "accounts/admin_dashboard.html", {"reported_posts": reported, "pictures": User.objects.exclude(avatar="").filter(avatar_approved=False, is_active=True).order_by("date_joined"), "payouts": payouts, "repeat_blocked": repeat_blocked, "safety": safety, "review_posts": JobPost.objects.filter(status=JobPost.Status.REVIEW).select_related("client", "category").order_by("created"), "repeat": repeat, "disputes": Dispute.objects.filter(outcome="").select_related("booking", "opened_by"), "pending": pending, "stats": stats, "trend": monthly_trend(), "categories": [(c, round(100 * c.n / top)) for c in categories]})


@staff_member_required
@require_POST
def review_provider(request, pk, decision):
    profile = get_object_or_404(ProviderProfile, pk=pk)
    if decision not in ("approve", "reject"):
        raise Http404
    if decision == "approve" and not profile.id_photo:
        messages.error(request, "This provider has not uploaded an ID photo yet.")
        return redirect("admin_dashboard")
    with transaction.atomic():
        if decision == "approve":
            profile.approved = True
        else:
            profile.user.is_active = False  # blocks login; the account is kept for the record
            profile.user.save()
        had_id = bool(profile.id_photo)
        profile.id_photo.delete(save=False)  # the ID is only needed for the decision
        profile.save()
        audit.log(request.user, f"provider.{decision}", f"Provider {profile.user.username}", (profile.city + " · " if profile.city else "") + ("ID checked and deleted" if had_id else "no ID on file"))
    return redirect("admin_dashboard")


@staff_member_required
def provider_id(request, pk):
    profile = get_object_or_404(ProviderProfile, pk=pk)
    if not profile.id_photo:
        raise Http404
    response = FileResponse(profile.id_photo.open("rb"))
    response["Cache-Control"] = "private, no-store"
    return response


@staff_member_required
@require_POST
def review_post(request, pk, decision):
    """Staff approve or reject an "Other" job post. Approving shows it to providers; rejecting removes it and tells the client."""
    if decision not in ("approve", "reject"):
        raise Http404
    reason = request.POST.get("reason", "").strip()[:200]
    with transaction.atomic():
        post = JobPost.objects.select_for_update().select_related("client").filter(pk=pk, status=JobPost.Status.REVIEW).first()
        if not post:  # the client removed it, or another staff member decided first
            messages.error(request, "That post is no longer waiting for review.")
            return redirect("admin_dashboard")
        title, client = post.title, post.client
        if decision == "approve":
            post.status = JobPost.Status.OPEN
            post.save(update_fields=["status"])
        else:
            post.delete()
        audit.log(request.user, f"post.{decision}", f"Post “{title}” by {client.username}", reason or post.description[:150])
    if decision == "approve":
        notify(client, f"Your request “{title}” was approved. Providers near you can see it now.", reverse("bookings:posts"))
    else:
        notify(client, f"Your request “{title}” was not approved." + (f" Reason: {reason}" if reason else " It doesn't meet our rules."), reverse("bookings:posts"))
    messages.success(request, f"Post {decision}d.")
    return redirect("admin_dashboard")


@staff_member_required
@require_POST
def safety_handled(request, pk):
    with transaction.atomic():
        report = get_object_or_404(SafetyReport.objects.select_for_update(), pk=pk, handled_at__isnull=True)
        report.handled_by, report.handled_at = request.user, timezone.now()
        report.save()
        audit.log(request.user, "safety.handled", f"Booking #{report.booking_id} {report.booking.title}", f"reported by {report.reporter.username}: {report.get_category_display()}")
    messages.success(request, "Marked as handled.")
    return redirect("admin_dashboard")


@staff_member_required
@require_POST
def payout_decide(request, pk, decision):
    if decision not in ("paid", "reject"):
        raise Http404
    with transaction.atomic():
        payout = ledger.settle_payout(pk, decision == "paid", request.user, request.POST.get("reference", "").strip())
        if payout is None:
            messages.error(request, "That payout was already handled.")
            return redirect("admin_dashboard")
        audit.log(request.user, f"payout.{decision}", f"Payout #{payout.pk} to {payout.provider.username}", f"₱{payout.amount} to {payout.pay_to}" + (f" ref {payout.reference}" if payout.reference else ""))
    notify(payout.provider, f"Your payout of ₱{payout.amount} was sent." if decision == "paid" else f"Your payout of ₱{payout.amount} could not be sent and was returned to your balance.", reverse("payments:wallet"))
    messages.success(request, "Payout marked paid." if decision == "paid" else "Payout returned to the provider.")
    return redirect("admin_dashboard")


@staff_member_required
def users(request):
    q = request.GET.get("q", "").strip()
    qs = User.objects.order_by("-date_joined")
    if q:
        qs = qs.filter(Q(username__icontains=q) | Q(email__icontains=q) | Q(phone__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q))
    page, query = paginate(request, qs, size=20)
    week = timezone.now() - timedelta(days=7)
    blocked = dict(AuditEntry.objects.filter(action="post.blocked", created__gte=week, actor__in=[u.pk for u in page]).values_list("actor").annotate(n=Count("pk")))
    for u in page:
        u.blocked_week = blocked.get(u.pk, 0)
    return render(request, "accounts/users.html", {"people": page, "query": query, "q": q})


@staff_member_required
@require_POST
def user_status(request, pk, action):
    """Suspend (blocks login at once, hides their listings and posts) or reinstate. The account and its history are kept."""
    if action not in ("suspend", "reinstate"):
        raise Http404
    person = get_object_or_404(User, pk=pk)
    reason = request.POST.get("reason", "").strip()[:200]
    if person.is_staff or person.is_superuser or person == request.user:
        messages.error(request, "Staff accounts can't be suspended here.")
    elif action == "suspend" and not reason:
        messages.error(request, "Write a reason so the audit log explains it.")
    elif person.username.startswith("deleted-"):
        messages.error(request, "That account was deleted by its owner.")
    else:
        person.is_active = action == "reinstate"
        person.save(update_fields=["is_active"])
        audit.log(request.user, f"user.{action}", f"User {person.username}", reason)
        messages.success(request, f"{person.username} {action}ed.")
    return redirect(request.POST.get("next") if url_has_allowed_host_and_scheme(request.POST.get("next", ""), {request.get_host()}) else "users")


@staff_member_required
@require_POST
def review_picture(request, pk, decision):
    """Approve a new profile picture, or reject it. Reject also removes an already approved picture (from the Users page)."""
    if decision not in ("approve", "reject"):
        raise Http404
    person = get_object_or_404(User, pk=pk)
    if person.avatar:
        with transaction.atomic():
            if decision == "approve":
                person.avatar_approved = True
            else:
                person.avatar.delete(save=False)
                person.avatar_approved = False
            person.save(update_fields=["avatar", "avatar_approved"])
            audit.log(request.user, f"picture.{decision}", f"User {person.username}")
        notify(person, "Your profile picture was approved." if decision == "approve" else "Your profile picture was removed because it doesn't meet our rules. You can upload a different one.", reverse("profile"))
    return redirect(request.POST.get("next") if url_has_allowed_host_and_scheme(request.POST.get("next", ""), {request.get_host()}) else "admin_dashboard")


@staff_member_required
def audit_log(request):
    page, query = paginate(request, AuditEntry.objects.all(), size=25)
    return render(request, "accounts/audit_log.html", {"entries": page, "query": query})


@login_required
def my_data(request):
    """Download a copy of your data, or delete your account (which anonymises it: see accounts/privacy.py)."""
    reasons = privacy.blockers(request.user)
    return render(request, "accounts/my_data.html", {"reasons": reasons})


@login_required
def export_data(request):
    body = json.dumps(privacy.export(request.user), indent=2, default=str, ensure_ascii=False)
    response = HttpResponse(body, content_type="application/json; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{settings.SITE_NAME.lower()}-my-data.json"'
    return response


@login_required
@require_POST
def delete_account(request):
    key = f"delete:{request.user.pk}"
    if throttle.blocked(key, 5):
        messages.error(request, TOO_MANY)
        return redirect("my_data")
    throttle.record(key, throttle.HOUR)
    if not request.user.check_password(request.POST.get("password", "")):
        messages.error(request, "That password is not right.")
        return redirect("my_data")
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=request.user.pk)
        reasons = privacy.blockers(user)
        if reasons:
            messages.error(request, "You can't delete your account yet: " + " ".join(reasons))
            return redirect("my_data")
        pk = user.pk
        privacy.anonymise(user)
        audit.log(None, "account.deleted", f"User #{pk}", "Deleted by the account owner")
    logout(request)
    messages.success(request, "Your account was deleted. Your name and contact details are gone.")
    return redirect("home")


@login_required
def profile(request):
    form = ProfileForm(request.POST or None, request.FILES or None, user=request.user)
    if form.is_valid():
        before = request.user.email
        form.save()
        if request.user.email and request.user.email != before:
            _demo_link(request, emailcheck.send_link(request.user))
        messages.success(request, "Profile saved." + (f" We sent a confirmation link to {request.user.email}." if request.user.email and request.user.email != before else ""))
        return redirect("profile")
    return render(request, "accounts/profile.html", {"form": form})
