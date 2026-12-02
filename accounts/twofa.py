"""Authenticator-app codes (TOTP, RFC 6238) for staff. No third-party package: it is HMAC-SHA1 over a 30-second counter."""
import base64
import hashlib
import hmac
import secrets
import struct
import time

SESSION_KEY = "staff_2fa_at"
SESSION_HOURS = 12
# Pages only staff use. Everything under these prefixes needs a verified code, on top of being logged in as staff.
STAFF_PREFIXES = ("/admin/", "/accounts/dashboard/", "/accounts/providers/", "/accounts/audit/", "/accounts/reports/", "/accounts/safety/", "/accounts/posts/", "/accounts/users/", "/accounts/payouts/", "/bookings/disputes/")


def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode()


def code_at(secret, step):
    digest = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 15
    return f"{(struct.unpack('>I', digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 10**6:06d}"


def check(device, code, now=None):
    """True if the code is valid for the current 30-second step (one step of clock drift allowed) and newer than the last one used."""
    step = int((now or time.time()) // 30)
    code = (code or "").strip().replace(" ", "")
    for s in (step - 1, step, step + 1):
        if s > device.last_step and hmac.compare_digest(code_at(device.secret, s), code):
            device.last_step = s
            device.save(update_fields=["last_step"])
            return True
    return False


def uri(user, secret):
    from django.conf import settings
    from urllib.parse import quote

    return f"otpauth://totp/{quote(settings.SITE_NAME)}:{quote(user.username)}?secret={secret}&issuer={quote(settings.SITE_NAME)}"


def verified(request):
    at = request.session.get(SESSION_KEY)
    return bool(at) and time.time() - at < SESSION_HOURS * 3600


def mark_verified(request):
    request.session[SESSION_KEY] = time.time()
