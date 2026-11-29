import json
from unittest import mock
from urllib.error import HTTPError

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import User

from . import push
from .models import PushDevice
from .service import notify

TOKEN = "t" * 40
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ACCOUNT = json.dumps({
    "project_id": "extra-hand-demo", "client_email": "svc@extra-hand-demo.iam.gserviceaccount.com",
    "private_key": KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode(),
})


class DeviceRegistrationTests(TestCase):
    def setUp(self):
        self.mia = User.objects.create_user("mia", password="x")
        self.ana = User.objects.create_user("ana", password="x")

    def post(self, body):
        return self.client.post(reverse("notifications:device"), json.dumps(body), content_type="application/json")

    def test_needs_a_signed_in_user(self):
        self.assertEqual(self.post({"token": TOKEN}).status_code, 302)
        self.assertEqual(PushDevice.objects.count(), 0)

    def test_stores_the_token_and_moves_it_to_whoever_is_signed_in_on_that_phone(self):
        self.client.force_login(self.mia)
        self.assertEqual(self.post({"token": TOKEN}).status_code, 204)
        self.client.force_login(self.ana)
        self.post({"token": TOKEN})
        self.assertEqual(list(PushDevice.objects.values_list("user__username", flat=True)), ["ana"])

    def test_rejects_junk(self):
        self.client.force_login(self.mia)
        for body in ({}, {"token": "short"}, {"token": "x" * 301}, {"token": ["a"]}):
            self.assertEqual(self.post(body).status_code, 400)
        self.assertEqual(self.client.post(reverse("notifications:device"), "not json", content_type="application/json").status_code, 400)

    def test_signing_out_stops_alerts_on_that_phone(self):
        self.client.force_login(self.mia)
        self.post({"token": TOKEN})
        self.client.post(reverse("logout"))
        self.assertEqual(PushDevice.objects.count(), 0)


class PushTests(TestCase):
    def setUp(self):
        self.mia = User.objects.create_user("mia", password="x", email="mia@example.com")
        PushDevice.objects.create(user=self.mia, token=TOKEN)

    @override_settings(FCM_SERVICE_ACCOUNT=ACCOUNT)
    def test_notify_pushes_to_the_users_phone(self):
        with mock.patch("notifications.push.send") as send:
            notify(self.mia, "New request", "/bookings/1/")
        send.assert_called_once_with(TOKEN, "Extra Hand", "New request", "/bookings/1/")

    def test_nothing_is_sent_without_firebase_settings(self):
        with mock.patch("notifications.push.send") as send:
            notify(self.mia, "New request", "/bookings/1/")
        send.assert_not_called()

    @override_settings(FCM_SERVICE_ACCOUNT=ACCOUNT)
    def test_a_push_failure_never_breaks_the_alert(self):
        with mock.patch("notifications.push.send", side_effect=OSError("down")):
            notify(self.mia, "New request", "/bookings/1/")
        self.assertEqual(self.mia.notifications.count(), 1)

    @override_settings(FCM_SERVICE_ACCOUNT=ACCOUNT)
    def test_a_phone_that_uninstalled_the_app_is_forgotten(self):
        gone = HTTPError("u", 404, "Not Found", {}, None)
        with mock.patch("notifications.push.send", side_effect=gone):
            notify(self.mia, "New request")
        self.assertEqual(PushDevice.objects.count(), 0)

    @override_settings(FCM_SERVICE_ACCOUNT=ACCOUNT)
    def test_sends_the_message_to_firebase_with_a_signed_token_request(self):
        push._cache = ("", 0)
        calls = []

        def fake_urlopen(request, timeout=None):
            calls.append(request)
            response = mock.MagicMock()
            response.__enter__.return_value.read.return_value = json.dumps({"access_token": "ya29.abc", "expires_in": 3600}).encode()
            return response

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            push.send(TOKEN, "Extra Hand", "Hello", "/x/")
        token_request, send_request = calls
        assertion = token_request.data.decode().split("assertion=")[1]
        claims = jwt.decode(assertion, KEY.public_key(), algorithms=["RS256"], audience=push.TOKEN_URL)
        self.assertEqual(claims["iss"], "svc@extra-hand-demo.iam.gserviceaccount.com")
        self.assertEqual(send_request.full_url, "https://fcm.googleapis.com/v1/projects/extra-hand-demo/messages:send")
        self.assertEqual(send_request.get_header("Authorization"), "Bearer ya29.abc")
        self.assertEqual(json.loads(send_request.data)["message"]["data"], {"url": "/x/"})
        push._cache = ("", 0)
