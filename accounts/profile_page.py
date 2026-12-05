"""The page about a person: who they are, how their last jobs went, and the one picture they chose to show."""
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Avg, Count, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from bookings.models import Booking, ClientReview, Dispute, Review
from catalog.views import listed_services
from notifications.service import notify

from . import audit, schedule
from .forms import PostForm
from .models import PostReport, ProfilePost, SavedProvider, User


def show(request, person):
    """Render the profile of `person` (already checked: the viewer may see it)."""
    provider = person.is_provider
    mine = Booking.objects.filter(provider=person) if provider else Booking.objects.filter(client=person)
    # Reviews received (a provider's come from clients, a client's from providers) and the ones this person wrote.
    received = Review.objects.filter(booking__provider=person) if provider else ClientReview.objects.filter(booking__client=person)
    written = ClientReview.objects.filter(booking__provider=person) if provider else Review.objects.filter(booking__client=person)
    ctx = {
        "p": person, "own": request.user == person,
        "stats": received.aggregate(rating=Avg("rating"), n=Count("id")),
        "recent_reviews": received.select_related("booking__client", "booking__provider").order_by("-created")[:5],
        "written_reviews": written.select_related("booking__client", "booking__provider").order_by("-created")[:5],
        # Finished jobs, and jobs that ended in a dispute: a bad outcome stays visible.
        "jobs": mine.filter(Q(status="completed") | Q(dispute__outcome__in=Dispute.Outcome.values)).select_related("review", "client_review", "dispute").order_by("-start")[:3],
        "post": getattr(person, "profile_post", None), "post_form": PostForm(instance=getattr(person, "profile_post", None)) if request.user == person else None,
        "reported": PostReport.objects.filter(post__user=person, reporter=request.user).exists() if request.user.is_authenticated else False,
    }
    if provider and request.user.is_authenticated and not request.user.is_provider:
        ctx["is_saved"] = SavedProvider.objects.filter(client=request.user, provider=person).exists()
    if provider:
        today = timezone.localdate()
        ctx.update(services=listed_services().filter(provider=person), cal=schedule.days(person, today, 14), cal_ok=schedule.week_confirmed(person, schedule.monday(today)))
    return render(request, "accounts/person.html", ctx)


@login_required
def person(request, pk):
    p = get_object_or_404(User.objects.select_related("provider_profile"), pk=pk, is_active=True)
    if p.is_provider and not p.provider_profile.approved and request.user != p and not request.user.is_staff:
        raise Http404
    return show(request, p)


@login_required
@require_POST
def post_save(request):
    post = getattr(request.user, "profile_post", None) or ProfilePost(user=request.user)
    form = PostForm(request.POST, request.FILES, instance=post)
    if form.is_valid():
        saved = form.save()
        if request.FILES.get("image"):
            PostReport.objects.filter(post=saved).delete()  # a new picture starts with a clean slate
        messages.success(request, "Posted.")
    else:
        messages.error(request, " ".join(e for errs in form.errors.values() for e in errs))
    return redirect("person", pk=request.user.pk)


@login_required
@require_POST
def post_delete(request):
    post = getattr(request.user, "profile_post", None)
    if post:
        post.image.delete(save=False)
        post.delete()
        messages.success(request, "Post removed.")
    return redirect("person", pk=request.user.pk)


@login_required
@require_POST
def post_report(request, pk):
    post = get_object_or_404(ProfilePost, pk=pk)
    if post.user == request.user:
        raise Http404
    _, new = PostReport.objects.get_or_create(post=post, reporter=request.user, defaults={"reason": request.POST.get("reason", "").strip()[:200]})
    if new:
        for staff in User.objects.filter(is_staff=True, is_active=True):
            notify(staff, f"A profile post by {post.user.username} was reported.", reverse("admin_dashboard"), collapse=True)
    messages.success(request, "Thank you. Our team will look at it.")
    return redirect("person", pk=post.user_id)


@staff_member_required
@require_POST
def post_review(request, pk, decision):
    """Staff delete a reported post, or dismiss the reports."""
    if decision not in ("delete", "dismiss"):
        raise Http404
    with transaction.atomic():
        post = get_object_or_404(ProfilePost.objects.select_related("user"), pk=pk)
        owner, caption = post.user, post.caption
        if decision == "delete":
            post.image.delete(save=False)
            post.delete()
        else:
            post.reports.all().delete()
        audit.log(request.user, f"profilepost.{decision}", f"User {owner.username}", caption[:150])
    if decision == "delete":
        notify(owner, "Your profile post was removed because it doesn't meet our rules.", reverse("person", args=[owner.pk]))
    messages.success(request, "Post removed." if decision == "delete" else "Reports dismissed.")
    return redirect("admin_dashboard")
