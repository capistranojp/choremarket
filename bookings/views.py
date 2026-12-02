import hmac
from datetime import timedelta

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Avg, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts import audit, schedule, throttle
from accounts.models import User
from catalog.models import Package
from config.pagination import paginate
from notifications.service import notify
from payments import ledger
from payments.fees import fee_for

from decimal import Decimal, InvalidOperation

from .forms import BookingForm, ClientReviewForm, DisputeForm, DisputeResponseForm, ReviewForm
from .models import Booking, ClientReview, Dispute, Review

S = Booking.Status
def who(user):
    return user.get_full_name() or user.username


def blocked(request):
    """True (with a message) when this user may not accept or create jobs: no verified phone, or an unfinished job from over 12 hours ago."""
    if not request.user.phone_verified:
        messages.error(request, "Verify your phone number first. It only takes a minute: see the banner on My bookings.")
        return True
    job = Booking.overdue_for(request.user)
    if job:
        messages.error(request, f"You can't do that yet: the code for {job.title} was never entered. Enter it or report a problem on My bookings first.")
    return bool(job)


# action -> (who may do it, statuses it applies to, new status)
ACTIONS = {
    "accept": ("provider", (S.PENDING,), S.CONFIRMED),
    "decline": ("provider", (S.PENDING,), S.DECLINED),
    "start": ("provider", (S.CONFIRMED,), S.IN_PROGRESS),
    "cancel": ("client", (S.PENDING, S.CONFIRMED), S.CANCELLED),
}
# action -> (who gets told, message)
TELL = {
    "accept": ("client", "{name} accepted your booking for {svc}."),
    "decline": ("client", "{name} declined your booking for {svc}. Your payment was returned. Reason: {reason}"),
    "start": ("client", "{name} started {svc}."),
    "cancel": ("provider", "{name} cancelled their booking for {svc}."),
}


@login_required
def create(request, package_id):
    package = get_object_or_404(Package, pk=package_id, retired=False, service__active=True, service__provider__is_active=True, service__provider__provider_profile__approved=True)
    if request.user.is_provider:
        raise PermissionDenied("Providers cannot book services.")
    if blocked(request):
        return redirect("bookings:mine")
    form = BookingForm(request.POST or None, package=package, client=request.user)
    if form.is_valid():
        try:
            with transaction.atomic():
                booking = form.save()
                ledger.hold(booking)
        except IntegrityError:  # two requests raced for the same slot; PostgreSQL rejected the second
            form.add_error(None, "The provider is already booked at that time. Please pick another slot.")
        except ledger.InsufficientFunds:
            form.add_error(None, "Your wallet balance is too low. Add demo funds on the Payments page first.")
        else:
            notify(booking.provider, f"New booking request from {who(request.user)} for {package.service.title}.", reverse("bookings:mine"))
            messages.success(request, "Request sent. The payment is held until the job is done.")
            return redirect("bookings:mine")
    return render(request, "bookings/create.html", {"form": form, "package": package})


@login_required
def mine(request):
    if request.user.is_provider:
        qs = Booking.objects.filter(provider=request.user)
    else:
        qs = Booking.objects.filter(client=request.user)
    qs = qs.select_related("package", "provider", "client", "review", "client_review", "dispute")
    page, query = paginate(request, qs)
    ctx = {"bookings": page, "query": query, "blocker": Booking.overdue_for(request.user)}
    if request.user.is_provider:
        ctx["calendar_ok"] = schedule.week_confirmed(request.user, schedule.monday(timezone.localdate()))
        week_ago = timezone.now() - timedelta(days=7)
        earned = request.user.ledger.filter(kind__in=("release", "fee", "commission"), created__gte=week_ago).aggregate(t=Sum("amount"))["t"]
        ctx["stats"] = {
            "pending": qs.filter(status=S.PENDING).count(),
            "earned_week": earned or 0,
            "completed": qs.filter(status=S.COMPLETED).count(),
            "rating": Review.objects.filter(booking__provider=request.user).aggregate(a=Avg("rating"))["a"],
        }
    return render(request, "bookings/mine.html", ctx)


@login_required
@require_POST
def act(request, pk, action):
    if action not in ACTIONS:
        raise Http404
    actor, allowed, new = ACTIONS[action]
    booking = get_object_or_404(Booking, pk=pk)
    owner = booking.provider if actor == "provider" else booking.client
    if owner != request.user:
        raise PermissionDenied
    if booking.status not in allowed:
        messages.error(request, "That action is not available for this booking.")
    elif action == "accept" and blocked(request):
        pass
    elif action == "decline" and not request.POST.get("reason", "").strip():
        messages.error(request, "Tell the client why you are declining.")
    elif action == "cancel" and booking.status == S.CONFIRMED and booking.start <= timezone.now():
        # After the start time the work may already be done, so a cancel would dodge the code. Use "Report a problem" instead.
        messages.error(request, "This job has started, so it can't be cancelled. Use Report a problem if something went wrong.")
    else:
        fee = booking.cancel_fee() if new == S.CANCELLED else 0  # worked out before the status changes
        with transaction.atomic():
            booking.status = new
            if action == "decline":
                booking.decline_reason = request.POST["reason"].strip()[:200]
            if new == S.CONFIRMED:
                booking.code = Booking.new_code()
            booking.save()
            if new in (S.DECLINED, S.CANCELLED):
                ledger.refund(booking, fee)
        to, text = TELL[action]
        text = text.format(name=who(request.user), svc=booking.title, reason=booking.decline_reason)
        if fee:
            text += f" You received a cancellation fee of ₱{fee}."
        notify(booking.provider if to == "provider" else booking.client, text, reverse("bookings:mine"))
        messages.success(request, f"Booking {booking.get_status_display().lower()}." + (f" A cancellation fee of ₱{fee} went to the provider." if fee else ""))
    return redirect("bookings:mine")


def open_code_dispute(booking, opened_by, reason):
    """Shared by the manual 'Report a problem' flow and the automatic one after too many wrong codes. Call inside a transaction."""
    Dispute.objects.create(booking=booking, opened_by=opened_by, reason=reason)
    booking.status = S.DISPUTED
    booking.save()


@login_required
@require_POST
def verify(request, pk):
    """The provider types the client's code after the work is done: the job completes and the payment is released."""
    with transaction.atomic():
        booking = get_object_or_404(Booking.objects.select_for_update(), pk=pk)
        if booking.provider != request.user:
            raise PermissionDenied
        if booking.status not in Booking.DISPUTABLE:
            messages.error(request, "That action is not available for this booking.")
            return redirect("bookings:mine")
        if booking.missing_photos:  # checked before the code, so a missing photo never costs a try
            messages.error(request, "Add your before, after and evidence photos on the Photos page first. Then you can finish the job.")
            return redirect("bookings:photos", pk=pk)
        if throttle.blocked(f"code:{request.user.pk}", 15):  # wrong codes across all of this provider's jobs
            messages.error(request, "Too many wrong codes. Please wait an hour or open a dispute.")
            return redirect("bookings:mine")
        if booking.code and hmac.compare_digest(request.POST.get("code", "").strip(), booking.code):
            booking.status = S.COMPLETED
            booking.save()
            ledger.release(booking)
            done = True
        else:
            done = False
            throttle.record(f"code:{request.user.pk}", throttle.HOUR)
            booking.code_attempts += 1
            if booking.code_attempts >= Booking.MAX_CODE_ATTEMPTS:
                # shortcut: guessing is stopped by sending the job to our team; a stricter lockout can come later.
                open_code_dispute(booking, request.user, f"The job code was entered wrongly {Booking.MAX_CODE_ATTEMPTS} times.")
            else:
                booking.save()
    if done:
        notify(booking.client, f"{who(request.user)} finished {booking.title}. Your payment was released.", reverse("bookings:mine"))
        messages.success(request, "Code accepted. The job is complete and your payment was released.")
    elif booking.status == S.DISPUTED:
        notify(booking.client, f"Too many wrong codes were entered for {booking.title}. The payment is on hold and our team will review it.", reverse("bookings:mine"))
        for staff in User.objects.filter(is_staff=True, is_active=True):
            notify(staff, f"New dispute for {booking.title}.", reverse("admin_dashboard"))
        messages.error(request, "Too many wrong codes. The job was sent to our team and the payment stays on hold.")
    else:
        messages.error(request, f"That code is not right. {Booking.MAX_CODE_ATTEMPTS - booking.code_attempts} tries left.")
    return redirect("bookings:mine")


@login_required
def receipt(request, pk):
    booking = get_object_or_404(Booking.objects.select_related("client", "provider", "package"), pk=pk, status=S.COMPLETED)
    if request.user not in (booking.client, booking.provider) and not request.user.is_staff:
        raise PermissionDenied
    d = getattr(booking, "dispute", None)
    paid = d.provider_share if d and d.provider_share else booking.price  # a split dispute pays the provider only part of the price
    fee = fee_for(paid)
    return render(request, "bookings/receipt.html", {"b": booking, "paid": paid, "refunded": booking.price - paid, "fee": fee, "provider_gets": paid - fee, "dispute": d})


@login_required
def review(request, pk):
    booking = get_object_or_404(Booking, pk=pk, client=request.user, status=S.COMPLETED)
    rated = Review.objects.filter(booking=booking).exists()  # asked first: building Review(booking=...) below fills booking.review
    if rated:
        messages.info(request, "You already rated this job.")
        return redirect("bookings:mine")
    form = ReviewForm(request.POST or None, instance=Review(booking=booking))  # Review.clean needs the booking while the form validates
    if form.is_valid():
        form.save()
        return redirect("bookings:mine")
    return render(request, "bookings/review.html", {"form": form, "booking": booking})


@login_required
def rate_client(request, pk):
    booking = get_object_or_404(Booking, pk=pk, provider=request.user, status=S.COMPLETED)
    if ClientReview.objects.filter(booking=booking).exists():
        messages.info(request, "You already rated this client.")
        return redirect("bookings:mine")
    form = ClientReviewForm(request.POST or None, instance=ClientReview(booking=booking))
    if form.is_valid():
        form.save()
        notify(booking.client, f"{who(request.user)} rated you for {booking.title}.", reverse("person", args=[booking.client.pk]))
        return redirect("bookings:mine")
    return render(request, "bookings/review.html", {"form": form, "booking": booking, "client_side": True})


@login_required
def open_dispute(request, pk):
    booking = get_object_or_404(Booking, pk=pk)
    if request.user not in (booking.client, booking.provider):
        raise PermissionDenied
    if booking.status not in Booking.DISPUTABLE:
        messages.error(request, "A dispute can only be opened before the job is completed.")
        return redirect("bookings:mine")
    form = DisputeForm(request.POST or None)
    if form.is_valid():
        with transaction.atomic():
            open_code_dispute(booking, request.user, form.cleaned_data["reason"])
        other = booking.provider if request.user == booking.client else booking.client
        notify(other, f"{who(request.user)} reported a problem with {booking.title}. The payment is on hold.", reverse("bookings:mine"))
        for staff in User.objects.filter(is_staff=True, is_active=True):
            notify(staff, f"New dispute for {booking.title}.", reverse("admin_dashboard"))
        messages.success(request, "Dispute opened. The payment stays on hold until our team decides.")
        return redirect("bookings:mine")
    return render(request, "bookings/dispute_form.html", {"form": form, "booking": booking})


@login_required
def dispute_respond(request, pk):
    """The person who did not open the dispute gets one chance to give their side."""
    dispute = get_object_or_404(Dispute.objects.select_related("booking__client", "booking__provider"), pk=pk)
    booking = dispute.booking
    if request.user not in (booking.client, booking.provider):
        raise PermissionDenied
    if request.user == dispute.opened_by or dispute.outcome or dispute.response:
        messages.error(request, "You can't add a statement to this dispute.")
        return redirect("bookings:mine")
    form = DisputeResponseForm(request.POST or None, instance=dispute)
    if form.is_valid():
        form.save()
        for staff in User.objects.filter(is_staff=True, is_active=True):
            notify(staff, f"{who(request.user)} added their side of the dispute for {booking.title}.", reverse("bookings:dispute_detail", args=[dispute.pk]))
        messages.success(request, "Thank you. Our team will read both sides. You can still add photos on the job's Photos page.")
        return redirect("bookings:mine")
    return render(request, "bookings/dispute_response.html", {"form": form, "booking": booking, "dispute": dispute})


@staff_member_required
def dispute_detail(request, pk):
    dispute = get_object_or_404(Dispute.objects.select_related("booking__provider", "booking__client", "opened_by"), pk=pk)
    audit.log(request.user, "dispute.viewed", f"Booking #{dispute.booking_id} {dispute.booking.title}")
    return render(request, "bookings/dispute_detail.html", {"half": (dispute.booking.price / 2).quantize(Decimal("0.01")), "d": dispute, "b": dispute.booking, "chat": dispute.booking.messages.select_related("sender"), "photos": dispute.booking.photos.select_related("uploaded_by")})


@staff_member_required
@require_POST
def dispute_resolve(request, pk, outcome):
    if outcome not in Dispute.Outcome.values:
        raise Http404
    with transaction.atomic():
        dispute = get_object_or_404(Dispute.objects.select_for_update(), pk=pk)
        if dispute.outcome:
            messages.error(request, "This dispute is already resolved.")
            return redirect("admin_dashboard")
        booking = dispute.booking
        share = None
        if outcome == Dispute.Outcome.SPLIT:
            try:
                share = Decimal(request.POST.get("share", "")).quantize(Decimal("0.01"))
                if not Decimal("0") < share < booking.price:
                    raise InvalidOperation
            except InvalidOperation:
                messages.error(request, f"Enter what the provider gets: more than ₱0 and less than ₱{booking.price}.")
                return redirect("bookings:dispute_detail", pk=pk)
        if outcome == Dispute.Outcome.REFUND:
            ledger.refund(booking)
            booking.status = S.CANCELLED
        elif share:
            ledger.split(booking, share)
            booking.status = S.COMPLETED
        else:
            ledger.release(booking)
            booking.status = S.COMPLETED
        booking.save()
        dispute.outcome, dispute.provider_share, dispute.resolved_by, dispute.resolved_at = outcome, share, request.user, timezone.now()
        dispute.save()
        audit.log(request.user, f"dispute.{outcome}", f"Booking #{booking.pk} {booking.title}", f"₱{booking.price} held{f', provider awarded ₱{share}' if share else ''}; client {booking.client.username}, provider {booking.provider.username}; opened by {dispute.opened_by.username}: {dispute.reason[:150]}")
    verdict = {"refund": "refunded to the client", "pay": "paid to the provider", "split": f"split: ₱{share} to the provider and ₱{booking.price - share if share else 0} back to the client"}[outcome]
    for person in (booking.client, booking.provider):
        notify(person, f"The dispute for {booking.title} was resolved: payment {verdict}.", reverse("bookings:mine"))
    messages.success(request, "Dispute resolved.")
    return redirect("admin_dashboard")
