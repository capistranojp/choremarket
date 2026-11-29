"""Email verification: a signed link that works for 3 days and only for the address it was sent to. Nothing is stored."""
from django.conf import settings
from django.core import signing
from django.core.mail import send_mail
from django.urls import reverse

SALT, MAX_AGE = "verify-email", 3 * 24 * 3600


def send_link(user):
    token = signing.dumps({"u": user.pk, "e": user.email}, salt=SALT)
    link = settings.SITE_URL + reverse("verify_email", args=[token])
    # shortcut: fail_silently, so a mail outage can't break signup; the person can press "Send again" on their profile.
    send_mail(f"{settings.SITE_NAME}: confirm your email", f"Confirm your email address for {settings.SITE_NAME}:\n\n{link}\n\nThe link works for 3 days. If you didn't sign up, ignore this email.\n", None, [user.email], fail_silently=True)
    return link


def confirm(token):
    """Mark the address verified. Returns the user, or None if the link is bad, old, or for an address that was since changed."""
    from .models import User

    try:
        data = signing.loads(token, salt=SALT, max_age=MAX_AGE)
    except signing.BadSignature:
        return None
    user = User.objects.filter(pk=data["u"], email=data["e"], is_active=True).first()
    if user and not user.email_verified:
        user.email_verified = True
        user.save(update_fields=["email_verified"])
    return user
