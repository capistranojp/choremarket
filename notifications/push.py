"""Push alerts to the Android app through Firebase Cloud Messaging (HTTP v1). Set FCM_SERVICE_ACCOUNT to the service-account JSON from your Firebase project."""
import json
import logging
import time
import urllib.parse
import urllib.request
from urllib.error import HTTPError

import jwt
from django.conf import settings

log = logging.getLogger(__name__)
TOKEN_URL = "https://oauth2.googleapis.com/token"
_cache = ("", 0)


def _access_token():
    global _cache
    if _cache[1] > time.time() + 60:
        return _cache[0]
    account, now = json.loads(settings.FCM_SERVICE_ACCOUNT), int(time.time())
    claims = {"iss": account["client_email"], "scope": "https://www.googleapis.com/auth/firebase.messaging", "aud": TOKEN_URL, "iat": now, "exp": now + 3600}
    form = urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": jwt.encode(claims, account["private_key"], algorithm="RS256")}).encode()
    with urllib.request.urlopen(urllib.request.Request(TOKEN_URL, form), timeout=10) as response:
        body = json.load(response)
    _cache = (body["access_token"], now + int(body["expires_in"]))
    return _cache[0]


def send(token, title, body, url=""):
    project = json.loads(settings.FCM_SERVICE_ACCOUNT)["project_id"]
    message = {"message": {"token": token, "notification": {"title": title, "body": body}, "data": {"url": url}, "android": {"priority": "HIGH"}}}
    request = urllib.request.Request(f"https://fcm.googleapis.com/v1/projects/{project}/messages:send", json.dumps(message).encode(),
                                     {"Authorization": f"Bearer {_access_token()}", "Content-Type": "application/json"})
    urllib.request.urlopen(request, timeout=10).close()


def send_to_user(user, text, url=""):
    """Push to every phone the user is signed in on. Never raises: a push failure must not break a booking."""
    if not settings.FCM_SERVICE_ACCOUNT:
        return
    # shortcut: sent one by one inside the request, like the email beside it; move to a background worker if alerts ever fan out widely.
    for device in list(user.push_devices.all()):
        try:
            send(device.token, settings.SITE_NAME, text, url)
        except HTTPError as e:
            if e.code == 404:  # Firebase's answer for a phone that uninstalled the app
                device.delete()
            else:
                log.warning("Push failed with HTTP %s", e.code)
        except Exception:
            log.exception("Push failed")
