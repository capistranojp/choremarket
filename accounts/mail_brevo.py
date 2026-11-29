"""Sends email through Brevo's HTTPS API. Free hosts such as Render block the SMTP ports (25, 465, 587), but HTTPS always works.
Set BREVO_API_KEY and DEFAULT_FROM_EMAIL (the address must be a sender you verified in Brevo)."""
import json
import urllib.request
from email.utils import parseaddr

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

URL = "https://api.brevo.com/v3/smtp/email"


class EmailBackend(BaseEmailBackend):
    # shortcut: plain text to the To: list only; cc, bcc, attachments and HTML are ignored. Nothing in this app uses them.
    def send_messages(self, email_messages):
        sent = 0
        for message in email_messages:
            name, address = parseaddr(message.from_email)
            body = {"sender": {"email": address, **({"name": name} if name else {})}, "to": [{"email": r} for r in message.to], "subject": message.subject, "textContent": message.body}
            request = urllib.request.Request(URL, json.dumps(body).encode(), {"api-key": settings.BREVO_API_KEY, "content-type": "application/json", "accept": "application/json"})
            try:
                urllib.request.urlopen(request, timeout=10).close()
                sent += 1
            except OSError:  # network trouble or an HTTP error (HTTPError is an OSError)
                if not self.fail_silently:
                    raise
        return sent
