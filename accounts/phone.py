"""Phone verification: a 6-digit code sent by SMS (or by email when CODE_CHANNEL is "email", used for the demo), valid for 10 minutes, 5 tries, one verified account per number."""
import hashlib
import hmac
import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.module_loading import import_string

CODE_TTL = timedelta(minutes=10)
RESEND_AFTER = timedelta(seconds=60)
MAX_TRIES = 5


def normalize(raw):
    """'0917 123 4567' -> '+639171234567'. Raises ValueError for anything that is not a plausible number."""
    s = re.sub(r"[\s\-()]", "", raw or "")
    if re.fullmatch(r"0\d{10}", s):  # Philippine local format
        s = "+63" + s[1:]
    if not re.fullmatch(r"\+\d{10,15}", s):
        raise ValueError("Enter a phone number like 0917 123 4567 or +63 917 123 4567.")
    return s


def console_sms(number, text):
    # shortcut: no SMS provider is wired in, so messages are printed (development) or logged by the server. Point SMS_SENDER at a
    # function(number, text) that calls Twilio, Semaphore, etc. before real use.
    # Codes are secrets: outside development and demo mode only a masked number is logged, never the text.
    if settings.DEBUG or settings.DEMO_MODE:
        print(f"[SMS to {number}] {text}")
    else:
        print(f"[SMS not sent: no provider set up] to {number[:4]}***{number[-2:]}")


def send_sms(number, text):
    import_string(settings.SMS_SENDER)(number, text)


def _hash(user, code):
    return hmac.new(settings.SECRET_KEY.encode(), f"{user.pk}:{code}".encode(), hashlib.sha256).hexdigest()


def send_code(user):
    """Send a fresh code by SMS or email. Returns False (and sends nothing) if one was sent less than a minute ago."""
    if settings.CODE_CHANNEL == "email" and not user.email:
        raise ValueError("No email address to send the code to.")
    now = timezone.now()
    if user.phone_code_sent and now - user.phone_code_sent < RESEND_AFTER:
        return False
    code = f"{secrets.randbelow(10**6):06d}"
    user.phone_code_hash, user.phone_code_sent, user.phone_code_expires, user.phone_code_tries = _hash(user, code), now, now + CODE_TTL, 0
    user.save(update_fields=["phone_code_hash", "phone_code_sent", "phone_code_expires", "phone_code_tries"])
    user.demo_code = code  # in memory for this request only; the view shows it when DEMO_MODE is on
    text = f"{settings.SITE_NAME} verification code: {code}. It expires in 10 minutes. Never share it."
    if settings.CODE_CHANNEL == "email":
        send_mail(f"{settings.SITE_NAME} verification code", text, None, [user.email])  # not fail_silently: the view tells the person if it failed
    else:
        send_sms(user.phone, text)
    return True


def check_code(user, code):
    """Returns '' on success, otherwise a message for the person."""
    if not user.phone_code_hash or not user.phone_code_expires or user.phone_code_expires < timezone.now():
        return "That code has expired. Send a new one."
    if user.phone_code_tries >= MAX_TRIES:
        return "Too many wrong tries. Send a new code."
    user.phone_code_tries += 1
    if not hmac.compare_digest(_hash(user, (code or "").strip()), user.phone_code_hash):
        user.save(update_fields=["phone_code_tries"])
        return "That code is not right."
    return mark_verified(user)


def mark_verified(user):
    """Verify the account's number once a code has been accepted. Returns '' on success, otherwise a message."""
    from .models import User

    if User.objects.filter(phone=user.phone, phone_verified=True).exclude(pk=user.pk).exists():
        return "That number is already verified on another account."
    user.phone_verified, user.phone_code_hash, user.phone_code_expires = True, "", None
    try:
        with transaction.atomic():
            user.save(update_fields=["phone_verified", "phone_code_hash", "phone_code_expires", "phone_code_tries"])
    except IntegrityError:  # two accounts verified the same number at the same moment
        user.phone_verified = False
        return "That number is already verified on another account."
    return ""
