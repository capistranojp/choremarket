"""Small fixed-window rate limiter: blocked(key, limit) asks, record(key, window) counts one event."""
from datetime import timedelta

from django.conf import settings
from django.db.models import F
from django.utils import timezone

from .models import Throttle

MINUTE, HOUR = timedelta(minutes=1), timedelta(hours=1)


def client_ip(request):
    value = request.META.get(settings.CLIENT_IP_HEADER, "")
    return value.split(",")[-1].strip() or "unknown"


def blocked(key, limit):
    return Throttle.objects.filter(key=key, reset_at__gt=timezone.now(), count__gte=limit).exists()


def record(key, window):
    now = timezone.now()
    if not Throttle.objects.filter(key=key, reset_at__gt=now).update(count=F("count") + 1):
        Throttle.objects.update_or_create(key=key, defaults={"count": 1, "reset_at": now + window})


def purge():
    """Delete expired counters. Run from the hourly job."""
    return Throttle.objects.filter(reset_at__lte=timezone.now()).delete()[0]
