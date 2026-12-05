"""Sends email from a Gmail account through Google's HTTPS API. Free hosts such as Render block SMTP ports (25, 465, 587), but HTTPS always works.
Set GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET and GMAIL_REFRESH_TOKEN (one-time setup in the README). Gmail sends as the signed-in account, whatever From says."""
import base64
import json
import time
import urllib.parse
import urllib.request
from email.message import EmailMessage

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

TOKEN_URL = "https://oauth2.googleapis.com/token"
SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
_token = {"value": "", "expires": 0.0}


def _access_token():
    if time.time() < _token["expires"]:
        return _token["value"]
    form = urllib.parse.urlencode({"client_id": settings.GMAIL_CLIENT_ID, "client_secret": settings.GMAIL_CLIENT_SECRET,
                                   "refresh_token": settings.GMAIL_REFRESH_TOKEN, "grant_type": "refresh_token"}).encode()
    with urllib.request.urlopen(urllib.request.Request(TOKEN_URL, form), timeout=10) as r:
        data = json.load(r)
    _token.update(value=data["access_token"], expires=time.time() + data.get("expires_in", 3600) - 60)
    return _token["value"]


class EmailBackend(BaseEmailBackend):
    # shortcut: plain text to the To: list only; cc, bcc, attachments and HTML are ignored. Nothing in this app uses them. Gmail's free limit is about 500 a day.
    def send_messages(self, email_messages):
        sent = 0
        for message in email_messages:
            mime = EmailMessage()
            mime["From"], mime["To"], mime["Subject"] = message.from_email, ", ".join(message.to), message.subject
            mime.set_content(message.body)
            raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()
            try:
                request = urllib.request.Request(SEND_URL, json.dumps({"raw": raw}).encode(), {"Authorization": "Bearer " + _access_token(), "Content-Type": "application/json"})
                urllib.request.urlopen(request, timeout=10).close()
                sent += 1
            except (OSError, KeyError, ValueError):  # network or HTTP error, or an unexpected token reply
                if not self.fail_silently:
                    raise
        return sent
