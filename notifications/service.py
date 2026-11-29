from django.conf import settings
from django.core.mail import send_mail

from . import push
from .models import Notification


def notify(user, text, url="", *, collapse=False):
    """Add an in-app notification and email the user if they have an address.

    collapse=True skips it while the user still has an unread one for the same link, so a burst of chat
    messages produces one alert instead of one per message.
    """
    if collapse and Notification.objects.filter(user=user, url=url, read=False).exists():
        return
    Notification.objects.create(user=user, text=text[:200], url=url)
    if user.email:
        # fail_silently: a mail outage must never break a booking.
        send_mail(f"{settings.SITE_NAME}: {text}", f"{text}\n\n{settings.SITE_URL}{url}\n", None, [user.email], fail_silently=True)
    push.send_to_user(user, text, url)
