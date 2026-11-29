import json

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import render
from django.views.decorators.http import require_POST

from config.pagination import paginate

from .models import Notification, PushDevice


@login_required
def inbox(request):
    page, query = paginate(request, request.user.notifications.all(), size=20)
    items = list(page)  # evaluated before marking read, so new ones still show as unread
    Notification.objects.filter(pk__in=[n.pk for n in items], read=False).update(read=True)  # only what was shown
    return render(request, "notifications/inbox.html", {"items": items, "page": page, "query": query})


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
