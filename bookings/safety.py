"""'I need help' on a job. Alerts every staff member by alert and email, and does not tell the other person."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from accounts import throttle
from accounts.models import User
from notifications.service import notify

from .forms import SafetyForm
from .models import Booking
from .views import who


@login_required
def report(request, pk):
    booking = get_object_or_404(Booking, pk=pk)
    if request.user not in (booking.client, booking.provider):
        raise PermissionDenied
    if not booking.chat_visible:
        raise Http404("You can report a problem once the provider has accepted the job.")
    form = SafetyForm(request.POST or None)
    if form.is_valid():
        if throttle.blocked(f"safety:{request.user.pk}", 10):
            messages.error(request, "You have sent several reports already. Our team has them. If you are in danger, call your local emergency number now.")
            return redirect("bookings:mine")
        throttle.record(f"safety:{request.user.pk}", throttle.HOUR)
        r = form.save(commit=False)
        r.booking, r.reporter = booking, request.user
        r.save()
        for staff in User.objects.filter(is_staff=True, is_active=True):
            notify(staff, f"SAFETY REPORT from {who(request.user)} on {booking.title}: {r.get_category_display()}.", reverse("admin_dashboard"))
        messages.success(request, "Our team has been alerted and will contact you at your verified phone number. If you are in danger, call your local emergency number now.")
        return redirect("bookings:mine")
    return render(request, "bookings/safety.html", {"form": form, "booking": booking})
