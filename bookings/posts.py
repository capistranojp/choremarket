"""Job posts: a client describes a job, nearby approved providers see it, and the first one to accept gets it."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from catalog.geo import distance_km
from config.pagination import paginate
from notifications.service import notify
from payments import ledger
from payments.models import balance
from accounts import audit
from accounts.models import User

from .forms import JobPostForm
from .models import Booking, JobPost
from .views import blocked, who


class Taken(Exception):
    pass


@login_required
def posts(request):
    if not request.user.is_provider:
        page, query = paginate(request, request.user.job_posts.all())
        return render(request, "bookings/posts.html", {"posts": page, "query": query})
    profile = getattr(request.user, "provider_profile", None)
    if not (profile and profile.approved):
        return render(request, "bookings/posts.html", {"unapproved": True})
    if profile.latitude is None:
        return render(request, "bookings/posts.html", {"no_pin": True})
    # shortcut: distance is worked out in Python over all open posts; add a bounding-box filter in SQL if there are thousands.
    nearby = []
    for post in JobPost.objects.filter(status=JobPost.Status.OPEN, client__is_active=True, start__gt=timezone.now()).select_related("category"):
        post.distance = distance_km(profile.latitude, profile.longitude, post.latitude, post.longitude)
        if post.distance <= JobPost.RADIUS_KM:
            nearby.append(post)
    nearby.sort(key=lambda p: (p.start, p.distance))
    page, query = paginate(request, nearby)
    return render(request, "bookings/posts.html", {"posts": page, "query": query, "radius": JobPost.RADIUS_KM})


@login_required
def jobs(request):
    """Every open job, near or far. Accepting is still limited to the provider's own service area."""
    profile = getattr(request.user, "provider_profile", None)
    if not request.user.is_provider:
        raise PermissionDenied
    if not (profile and profile.approved):
        return render(request, "bookings/jobs.html", {"unapproved": True})
    # shortcut: same as posts(), every open post is loaded and measured in Python.
    open_posts = list(JobPost.objects.filter(status=JobPost.Status.OPEN, client__is_active=True, start__gt=timezone.now()).select_related("category").order_by("start"))
    for post in open_posts:
        post.distance = None if profile.latitude is None else distance_km(profile.latitude, profile.longitude, post.latitude, post.longitude)
        post.in_area = post.distance is not None and post.distance <= JobPost.RADIUS_KM
    page, query = paginate(request, open_posts)
    return render(request, "bookings/jobs.html", {"posts": page, "query": query, "radius": JobPost.RADIUS_KM, "no_pin": profile.latitude is None})


@login_required
def post_new(request):
    if request.user.is_provider:
        raise PermissionDenied("Providers cannot post jobs.")
    if blocked(request):
        return redirect("bookings:posts")
    form = JobPostForm(request.POST or None)
    if form.is_valid():
        custom = form.cleaned_data["category"].custom
        if balance(request.user) < form.cleaned_data["budget"]:
            form.add_error("budget", "Your wallet balance is lower than this budget. Add demo funds on the Payments page first.")
        elif custom and request.user.job_posts.filter(status=JobPost.Status.REVIEW).count() >= JobPost.MAX_IN_REVIEW:
            form.add_error("category", f"You already have {JobPost.MAX_IN_REVIEW} Other requests waiting for review. Wait for a decision or remove one.")
        else:
            post = form.save(commit=False)
            post.client = request.user
            post.status = JobPost.Status.REVIEW if custom else JobPost.Status.OPEN
            post.save()
            if custom:
                for staff in User.objects.filter(is_staff=True, is_active=True):
                    notify(staff, f"New Other request to review: {post.title}.", reverse("admin_dashboard"))
                messages.success(request, "Posted. Other requests are checked by our team first, so providers will see it once it is approved.")
            else:
                messages.success(request, "Job posted. Providers near you can see it now.")
            return redirect("bookings:posts")
    elif form.is_bound and form.flagged:
        audit.log(request.user, "post.blocked", request.user.username, (request.POST.get("title", "") + ": " + request.POST.get("description", ""))[:300])
    return render(request, "bookings/post_form.html", {"form": form})


@login_required
@require_POST
def post_delete(request, pk):
    # One conditional DELETE, so it cannot race with a provider accepting the same post.
    gone, _ = JobPost.objects.filter(pk=pk, client=request.user, status__in=(JobPost.Status.OPEN, JobPost.Status.REVIEW)).delete()
    if gone:
        messages.success(request, "Job post removed.")
    else:
        messages.error(request, "That post can't be removed: it is already booked.")
    return redirect("bookings:posts")


@login_required
@require_POST
def post_accept(request, pk):
    profile = getattr(request.user, "provider_profile", None)
    if not (request.user.is_provider and profile and profile.approved):
        raise PermissionDenied
    if blocked(request):
        return redirect("bookings:posts")
    post = get_object_or_404(JobPost, pk=pk)
    if profile.latitude is None or distance_km(profile.latitude, profile.longitude, post.latitude, post.longitude) > JobPost.RADIUS_KM:
        raise PermissionDenied("This job is outside your service area.")
    try:
        with transaction.atomic():
            # The claim is one conditional UPDATE: only one provider can flip it from open, on any database.
            if not JobPost.objects.filter(pk=pk, status=JobPost.Status.OPEN, client__is_active=True, start__gt=timezone.now()).update(status=JobPost.Status.BOOKED):
                raise Taken
            booking = Booking.objects.create(
                client=post.client, provider=request.user, title=post.title, minutes=post.duration_minutes, price=post.budget,
                start=post.start, address=post.address, notes=post.description, status=Booking.Status.CONFIRMED, code=Booking.new_code(),
            )
            ledger.hold(booking)
            JobPost.objects.filter(pk=pk).update(booking=booking)
    except Taken:
        messages.error(request, "Sorry, that job was just taken or removed.")
    except ValidationError as e:  # the overlap check: this provider already has a job at that time
        messages.error(request, " ".join(e.messages))
    except IntegrityError:  # same, caught by the PostgreSQL constraint when two requests race
        messages.error(request, "You are already booked at that time.")
    except ledger.InsufficientFunds:
        notify(post.client, f"A provider wanted to take “{post.title}” but your wallet balance is too low. Add funds so it can be booked.", reverse("payments:wallet"))
        messages.error(request, "The client's wallet can't cover this job right now, so it was not booked.")
    else:
        notify(post.client, f"{who(request.user)} accepted your job “{post.title}”. Your job code is on My bookings.", reverse("bookings:mine"))
        messages.success(request, "Job booked! The client's address is now on My bookings.")
        return redirect("bookings:mine")
    return redirect("bookings:posts")
