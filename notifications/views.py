import json

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from chat.models import Message

from .models import Notification, PushDevice


@login_required
def panel(request):
    """The list inside the pop-up. Looking does not mark anything read: closing the pop-up does (see read_all)."""
    return render(request, "notifications/_panel.html", {"items": request.user.notifications.all()[:20]})


@login_required
@require_POST
def read_all(request):
    request.user.notifications.filter(read=False).update(read=True)
    return HttpResponse(status=204)


@login_required
def live(request):
    """Polled every few seconds by every open page, so the bell and message counts change without a reload."""
    return JsonResponse({"notifications": request.user.notifications.filter(read=False).count(), "chat": Message.unread_for(request.user).count()})


@login_required
@require_POST
def register_device(request):
    """The app posts its Firebase token after sign-in. A token belongs to one person at a time, so it moves to whoever is signed in on that phone."""
    try:
        token = str(json.loads(request.body)["token"]).strip()
    except (ValueError, KeyError, TypeError):
        return HttpResponseBadRequest("A token is needed.")
    if not 20 <= len(token) <= 300:
        return HttpResponseBadRequest("That token does not look right.")
    PushDevice.objects.update_or_create(token=token, defaults={"user": request.user})
    return HttpResponse(status=204)
