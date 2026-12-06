from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Avg, Count, F, Min, Prefetch, Q
from django.shortcuts import get_object_or_404, redirect, render

from bookings.models import Review
from config.pagination import paginate

from .forms import PackageFormSet, ServiceForm
from .geo import distance_km
from .models import Category, Package, Service


def listed_services():
    return (
        Service.objects.filter(active=True, provider__is_active=True, provider__provider_profile__approved=True)
        .select_related("provider__provider_profile", "category")
        .annotate(
            min_price=Min("packages__price", filter=Q(packages__retired=False)),
            rating=Avg("packages__bookings__review__rating"),
            reviews=Count("packages__bookings__review", distinct=True),
        )
        .filter(min_price__isnull=False)
    )


def home(request):
    from bookings.models import Booking

    user, status = request.user, {}
    if user.is_authenticated and user.is_provider:
        status["waiting"] = user.jobs.filter(status=Booking.Status.PENDING).count()
    elif user.is_authenticated:
        status["active"] = user.bookings.filter(status__in=Booking.BLOCKING).count()
    return render(request, "catalog/home.html", {
        "categories": Category.objects.filter(custom=False),
        # Most-reviewed first, so one lone 5-star review cannot outrank everyone; unrated services come last.
        "featured": listed_services().exclude(provider=user.pk if user.is_authenticated else 0).order_by("-reviews", F("rating").desc(nulls_last=True), "-pk")[:4],
        "status": status,
    })


def provider(request, pk):
    """A provider's public page: picture, short bio and everything they offer."""
    person = get_object_or_404(get_user_model().objects.select_related("provider_profile"), pk=pk, role="provider", is_active=True, provider_profile__approved=True)
    from accounts import profile_page  # imported here: profile_page uses listed_services from this module

    return profile_page.show(request, person)


def _number(value, low, high):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if low <= number <= high else None  # NaN fails this comparison too


def search(request):
    qs, g = listed_services(), request.GET
    if g.get("q"):
        qs = qs.filter(Q(title__icontains=g["q"]) | Q(description__icontains=g["q"]))
    if g.get("category"):
        qs = qs.filter(category__slug=g["category"])
    if g.get("max_price"):
        qs = qs.filter(min_price__lte=g["max_price"])
    if g.get("min_rating"):
        qs = qs.filter(rating__gte=g["min_rating"])
    qs = qs.order_by({"price": "min_price", "rating": "-rating"}.get(g.get("sort"), "-created"))
    services, lat, lng = list(qs), _number(g.get("lat"), -90, 90), _number(g.get("lng"), -180, 180)
    if lat is not None and lng is not None:
        # shortcut: distance is computed in Python over the already-filtered list; move to PostGIS if listings reach the thousands.
        for s in services:
            p = s.provider.provider_profile
            s.distance_km = None if p.latitude is None else distance_km(lat, lng, p.latitude, p.longitude)
        radius = _number(g.get("radius"), 0.1, 100)
        if radius:
            services = [s for s in services if s.distance_km is not None and s.distance_km <= radius]
        if g.get("sort") == "distance":
            services.sort(key=lambda s: (s.distance_km is None, s.distance_km))
    page, query = paginate(request, services)
    ctx = {"services": page, "query": query, "categories": Category.objects.filter(custom=False), "g": g, "located": lat is not None and lng is not None, "radii": ["1", "3", "5", "10", "25"]}
    # HTMX swaps just the results list when filters change. Boosted links also send HX-Request, so go by the target, or the nav link would load a bare list.
    template = "catalog/_results.html" if request.headers.get("HX-Target") == "results" else "catalog/search.html"
    return render(request, template, ctx)


def detail(request, pk):
    service = get_object_or_404(listed_services(), pk=pk)
    reviews = Review.objects.filter(booking__package__service=service).select_related("booking__client")
    return render(request, "catalog/detail.html", {"service": service, "packages": service.packages.filter(retired=False), "reviews": reviews})


def _provider_only(user):
    if not (user.is_authenticated and user.is_provider):
        raise PermissionDenied


@login_required
def my_services(request):
    _provider_only(request.user)
    return render(request, "catalog/my_services.html", {"services": request.user.services.select_related("category").prefetch_related(Prefetch("packages", queryset=Package.objects.filter(retired=False)))})


@login_required
def service_form(request, pk=None):
    _provider_only(request.user)
    service = get_object_or_404(Service, pk=pk, provider=request.user) if pk else None
    form = ServiceForm(request.POST or None, request.FILES or None, instance=service)
    formset = PackageFormSet(request.POST or None, instance=service or Service(provider=request.user), queryset=Package.objects.filter(retired=False))
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        with transaction.atomic():
            saved = form.save(commit=False)
            saved.provider = request.user
            saved.save()
            formset.instance = saved
            formset.save()
        if formset.retired_count:
            messages.info(request, f"{formset.retired_count} package(s) already had bookings, so they were hidden instead of deleted. Your booking history is unchanged.")
        if not request.user.provider_profile.approved:
            messages.info(request, "Saved. Your services will be listed once an admin approves your account.")
        else:
            messages.success(request, "Service saved.")
        return redirect("my_services")
    return render(request, "catalog/service_form.html", {"form": form, "formset": formset, "service": service})
