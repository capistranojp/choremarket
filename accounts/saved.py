"""Saved providers: a client's shortlist."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Avg
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .models import SavedProvider, User


def _client_only(user):
    if user.is_provider:
        raise PermissionDenied("Only clients save providers.")


@login_required
def saved(request):
    _client_only(request.user)
    rows = SavedProvider.objects.filter(client=request.user, provider__is_active=True, provider__provider_profile__approved=True).select_related("provider__provider_profile")
    ratings = dict(User.objects.filter(pk__in=[r.provider_id for r in rows]).annotate(r=Avg("jobs__review__rating")).values_list("pk", "r"))
    for r in rows:
        r.rating = ratings.get(r.provider_id)
    return render(request, "accounts/saved.html", {"rows": rows})


@login_required
@require_POST
def toggle(request, pk):
    _client_only(request.user)
    provider = get_object_or_404(User, pk=pk, role="provider", is_active=True, provider_profile__approved=True)
    row, new = SavedProvider.objects.get_or_create(client=request.user, provider=provider)
    if not new:
        row.delete()
    messages.success(request, f"{provider.first_name or provider.username} saved." if new else "Removed from your saved providers.")
    return redirect(request.POST.get("next") if request.POST.get("next", "").startswith("/") and not request.POST["next"].startswith("//") else "saved")
