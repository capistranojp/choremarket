"""Before/after photos on a booking. Files are private: they are only served to the two people on the job and to staff."""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render

from accounts import twofa

from .forms import PhotoForm
from .models import Booking, JobPhoto


@login_required
def photos(request, pk):
    booking = get_object_or_404(Booking, pk=pk)
    if request.user not in (booking.client, booking.provider):
        raise PermissionDenied
    if not booking.chat_visible:
        raise Http404("Photos open after the provider accepts the booking.")
    can_add = booking.status in Booking.CHAT_OPEN
    form = PhotoForm(request.POST or None, request.FILES or None)
    if request.method == "POST":
        if not can_add:
            messages.error(request, "This job is finished, so photos can't be added.")
        elif booking.photos.count() >= JobPhoto.MAX_PER_BOOKING:
            messages.error(request, f"A job can have at most {JobPhoto.MAX_PER_BOOKING} photos.")
        elif form.is_valid():
            photo = form.save(commit=False)
            photo.booking, photo.uploaded_by = booking, request.user
            photo.save()
            messages.success(request, "Photo added.")
            return redirect("bookings:photos", pk=pk)
    return render(request, "bookings/photos.html", {"booking": booking, "photos": booking.photos.select_related("uploaded_by"), "form": form, "can_add": can_add})


@login_required
def photo_file(request, pk):
    photo = get_object_or_404(JobPhoto.objects.select_related("booking"), pk=pk)
    b = photo.booking
    party = request.user in (b.client, b.provider)
    # Staff who are not on the job look at it for a dispute, so they need the same second factor as the admin pages.
    if not party and not (request.user.is_staff and (twofa.verified(request) or not settings.STAFF_2FA_REQUIRED)):
        raise PermissionDenied
    response = FileResponse(photo.image.open("rb"))
    response["Cache-Control"] = "private, max-age=3600"
    return response
