"""Sends the verification text through Semaphore (https://semaphore.co), a Philippine SMS gateway. Set SMS_SENDER=accounts.sms_semaphore.send and SEMAPHORE_API_KEY."""
import json
import re
import urllib.parse
import urllib.request

from django.conf import settings

URL = "https://api.semaphore.co/api/v4/otp"  # the OTP route: costs 2 credits per text and has no rate limit


class SMSError(Exception):
    pass


def send(number, text):
    """Our message already contains the 6-digit code, so hand Semaphore the code and a {otp} placeholder (otherwise it would append its own)."""
    match = re.search(r"\b(\d{6})\b", text)
    if not match:
        raise SMSError("No 6-digit code in the message.")
    params = {"apikey": settings.SEMAPHORE_API_KEY, "number": number.lstrip("+"), "message": text.replace(match.group(1), "{otp}", 1), "code": match.group(1)}
    if settings.SEMAPHORE_SENDER:
        params["sendername"] = settings.SEMAPHORE_SENDER
    try:
        with urllib.request.urlopen(urllib.request.Request(URL, urllib.parse.urlencode(params).encode()), timeout=10) as response:
            body = json.loads(response.read() or b"[]")
    except (OSError, ValueError) as e:  # network trouble, HTTP errors, or an unreadable reply
        raise SMSError(str(e)) from e
    # shortcut: a "queued" reply means Semaphore took the text, not that the phone got it; check delivery in their dashboard.
    if not body or (isinstance(body, list) and body[0].get("status") == "Failed"):
        raise SMSError(f"Semaphore refused the message: {body}")
