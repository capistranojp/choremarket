import io
import os
import json
import re
import shutil
import tempfile
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.mail import EmailMessage
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from payments.models import Payout

from . import phone, throttle, twofa
from .mail_brevo import EmailBackend as BrevoBackend
from .models import AuditEntry, ProviderProfile, StaffDevice, Throttle, User

SENT = []


def fake_sms(number, text):
    SENT.append((number, text))


@override_settings(SMS_SENDER="accounts.tests.fake_sms")
class PhoneVerificationTests(TestCase):
    def setUp(self):
        SENT.clear()
        self.user = User.objects.create_user("mia", password="x", phone="+639171234567")
        self.client.force_login(self.user)

    def send(self):
        return self.client.post(reverse("verify_phone"), {"send": "1"})

    def code(self):
        return SENT[-1][1].split("code: ")[1][:6]

    def verify(self, code):
        return self.client.post(reverse("verify_phone"), {"code": code})

    def test_normalize(self):
        self.assertEqual(phone.normalize("0917 123-4567"), "+639171234567")
        self.assertEqual(phone.normalize("+63 917 123 4567"), "+639171234567")
        for bad in ("", "123", "abc", "09171"):
            with self.assertRaises(ValueError):
                phone.normalize(bad)

    def test_right_code_verifies(self):
        self.send()
        self.assertEqual(SENT[0][0], "+639171234567")
        self.verify(self.code())
        self.user.refresh_from_db()
        self.assertTrue(self.user.phone_verified)
        self.assertEqual(self.user.phone_code_hash, "")  # no code left behind

    def test_the_code_is_not_stored_in_clear(self):
        self.send()
        self.user.refresh_from_db()
        self.assertNotIn(self.code(), self.user.phone_code_hash)

    def test_wrong_code_then_lockout_after_five(self):
        self.send()
        real = self.code()
        wrong = "000000" if real != "000000" else "111111"
        for _ in range(5):
            self.verify(wrong)
        self.verify(real)  # the right code no longer works: a new one is needed
        self.user.refresh_from_db()
        self.assertFalse(self.user.phone_verified)

    def test_expired_code_is_refused(self):
        self.send()
        User.objects.filter(pk=self.user.pk).update(phone_code_expires=timezone.now() - timedelta(seconds=1))
        self.verify(self.code())
        self.user.refresh_from_db()
        self.assertFalse(self.user.phone_verified)

    def test_resend_needs_a_minute(self):
        self.send()
        self.send()
        self.assertEqual(len(SENT), 1)
        User.objects.filter(pk=self.user.pk).update(phone_code_sent=timezone.now() - timedelta(minutes=2))
        self.send()
        self.assertEqual(len(SENT), 2)

    def test_a_number_can_be_verified_on_one_account_only(self):
        User.objects.create_user("bo", password="x", phone="+639171234567", phone_verified=True)
        self.send()
        self.verify(self.code())
        self.user.refresh_from_db()
        self.assertFalse(self.user.phone_verified)

    def test_changing_the_number_needs_a_new_verification(self):
        User.objects.filter(pk=self.user.pk).update(phone_verified=True)
        self.client.post(reverse("profile"), {"phone": "0917 123 4567"})  # same number, written differently
        self.user.refresh_from_db()
        self.assertTrue(self.user.phone_verified)
        self.client.post(reverse("profile"), {"phone": "09189998888"})
        self.user.refresh_from_db()
        self.assertEqual((self.user.phone, self.user.phone_verified), ("+639189998888", False))

    def test_signup_requires_a_valid_phone_and_leads_to_verification(self):
        self.client.logout()
        data = {"username": "zed", "first_name": "Z", "last_name": "Z", "email": "zed@example.com", "role": "client", "birth_date": "2000-01-01", "agree": "on", "password1": "Str0ng-pass-99", "password2": "Str0ng-pass-99"}
        self.assertContains(self.client.post(reverse("signup"), {**data, "phone": ""}), "required")
        self.assertContains(self.client.post(reverse("signup"), {**data, "phone": "12"}), "Enter a phone number")
        r = self.client.post(reverse("signup"), {**data, "phone": "0918 555 1212"})
        self.assertRedirects(r, reverse("verify_phone"))
        self.assertEqual(User.objects.get(username="zed").phone, "+639185551212")


class ConsentAndLoggingTests(TestCase):
    data = {"username": "zed", "first_name": "Z", "last_name": "Z", "email": "zed@example.com", "role": "client", "birth_date": "2000-01-01", "phone": "0918 555 1212", "password1": "Str0ng-pass-99", "password2": "Str0ng-pass-99"}

    def test_signup_needs_the_terms_box_and_records_when_it_was_ticked(self):
        self.assertEqual(self.client.post(reverse("signup"), self.data).status_code, 200)
        self.assertFalse(User.objects.filter(username="zed").exists())
        self.client.post(reverse("signup"), {**self.data, "agree": "on"})
        self.assertIsNotNone(User.objects.get(username="zed").terms_accepted_at)

    @staticmethod
    def png():
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (4, 4), "white").save(buf, "PNG")
        return buf.getvalue()

    def test_id_photo_needs_consent(self):
        from accounts.forms import ProfileForm
        from .models import ProviderProfile
        u = User.objects.create_user("pro", password="x", role="provider")
        ProviderProfile.objects.create(user=u)
        f = ProfileForm({"first_name": "P", "last_name": "P", "email": "p@example.com"}, {"id_photo": SimpleUploadedFile("id.png", self.png(), "image/png")}, user=u)
        self.assertIn("id_consent", f.errors)

    @override_settings(DEBUG=False, DEMO_MODE=False)
    def test_sms_text_is_not_logged_outside_development(self):
        from io import StringIO
        from contextlib import redirect_stdout
        from accounts.phone import console_sms
        out = StringIO()
        with redirect_stdout(out):
            console_sms("+639171234567", "Your code: 123456")
        self.assertNotIn("123456", out.getvalue())
        self.assertNotIn("9171234567", out.getvalue())


class ThrottleTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("mia", password="right-pass-1")

    def login(self, password="wrong", username="mia", **extra):
        return self.client.post(reverse("login"), {"username": username, "password": password}, **extra)

    def test_five_failures_lock_that_username_even_for_the_right_password(self):
        for _ in range(5):
            self.assertContains(self.login(), "enter a correct")
        self.assertContains(self.login("right-pass-1"), "Too many attempts")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_other_usernames_are_not_locked_by_it(self):
        for _ in range(5):
            self.login()
        User.objects.create_user("bo", password="right-pass-2")
        self.login("right-pass-2", "bo")
        self.assertIn("_auth_user_id", self.client.session)

    def test_successful_logins_do_not_count(self):
        for _ in range(8):
            self.assertEqual(self.login("right-pass-1").status_code, 302)
            self.client.logout()

    def test_the_ip_limit_applies_across_usernames(self):
        for i in range(20):
            self.login(username=f"ghost{i}")
        self.assertContains(self.login("right-pass-1"), "Too many attempts")

    def test_the_window_expires(self):
        for _ in range(5):
            self.login()
        Throttle.objects.update(reset_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.login("right-pass-1").status_code, 302)

    def test_purge_removes_only_expired_counters(self):
        throttle.record("a", throttle.HOUR)
        throttle.record("b", throttle.HOUR)
        Throttle.objects.filter(key="a").update(reset_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(throttle.purge(), 1)
        self.assertEqual(list(Throttle.objects.values_list("key", flat=True)), ["b"])

    def test_signup_is_limited_per_ip(self):
        for _ in range(10):
            self.client.post(reverse("signup"), {})
        self.assertContains(self.client.post(reverse("signup"), {}), "Too many attempts")

    def test_the_proxy_header_is_used_when_configured(self):
        with override_settings(CLIENT_IP_HEADER="HTTP_X_FORWARDED_FOR"):
            for i in range(20):
                self.login(username=f"g{i}", HTTP_X_FORWARDED_FOR="9.9.9.9, 1.1.1.1")
            self.assertContains(self.login("right-pass-1", HTTP_X_FORWARDED_FOR="8.8.8.8, 1.1.1.1"), "Too many attempts")  # same last hop
            self.assertEqual(self.login("right-pass-1", HTTP_X_FORWARDED_FOR="8.8.8.8, 2.2.2.2").status_code, 302)

    @override_settings(SMS_SENDER="accounts.tests.fake_sms")
    def test_texts_are_limited_to_five_an_hour(self):
        SENT.clear()
        self.user.phone = "+639171234567"
        self.user.save()
        self.client.force_login(self.user)
        for _ in range(7):
            User.objects.filter(pk=self.user.pk).update(phone_code_sent=None)
            self.client.post(reverse("verify_phone"), {"send": "1"})
        self.assertEqual(len(SENT), 5)


class TwoFactorTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user("boss", password="x", is_staff=True)
        self.client.force_login(self.staff)

    def device(self):
        return StaffDevice.objects.get(user=self.staff)

    def now_code(self):
        d = self.device()
        return twofa.code_at(d.secret, int(timezone.now().timestamp() // 30))

    def enrol(self):
        self.client.get(reverse("staff_2fa"))
        return self.client.post(reverse("staff_2fa"), {"code": self.now_code()})

    def test_rfc_6238_test_vector(self):
        # RFC 6238 appendix B: secret "12345678901234567890", time 59 -> 94287082; we use the last 6 digits.
        import base64

        self.assertEqual(twofa.code_at(base64.b32encode(b"12345678901234567890").decode(), 59 // 30), "287082")

    def test_staff_pages_need_the_code_and_ordinary_pages_do_not(self):
        for url in (reverse("admin_dashboard"), "/admin/", reverse("bookings:dispute_detail", args=[1])):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 302)
            self.assertTrue(r["Location"].startswith(reverse("staff_2fa")))
        self.assertEqual(self.client.get(reverse("home")).status_code, 200)  # staff can still browse as anyone else

    def test_first_visit_enrols_then_opens_the_page(self):
        r = self.client.get(reverse("staff_2fa"))
        self.assertContains(r, "Set up two-factor login")
        r = self.client.post(reverse("staff_2fa") + "?next=/accounts/dashboard/", {"code": self.now_code()})
        self.assertRedirects(r, "/accounts/dashboard/")
        self.assertTrue(self.device().confirmed)
        self.assertEqual(self.client.get(reverse("admin_dashboard")).status_code, 200)
        self.assertEqual(AuditEntry.objects.filter(action="2fa.enrolled", actor=self.staff).count(), 1)

    def test_wrong_code_is_refused_and_does_not_confirm(self):
        self.client.get(reverse("staff_2fa"))
        self.client.post(reverse("staff_2fa"), {"code": "000000" if self.now_code() != "000000" else "111111"})
        self.assertFalse(self.device().confirmed)
        self.assertEqual(self.client.get(reverse("admin_dashboard")).status_code, 302)

    def test_a_code_cannot_be_used_twice(self):
        self.enrol()
        self.client.logout()
        self.client.force_login(self.staff)
        self.client.post(reverse("staff_2fa"), {"code": self.now_code()})  # same 30-second step as the enrolment
        self.assertEqual(self.client.get(reverse("admin_dashboard")).status_code, 302)

    def test_later_sessions_are_asked_for_a_code_not_a_new_setup(self):
        self.enrol()
        self.client.logout()
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse("staff_2fa")), "Enter your code")

    def test_the_session_flag_expires(self):
        self.enrol()
        s = self.client.session
        s[twofa.SESSION_KEY] = timezone.now().timestamp() - 13 * 3600
        s.save()
        self.assertEqual(self.client.get(reverse("admin_dashboard")).status_code, 302)

    def test_guessing_is_throttled(self):
        self.client.get(reverse("staff_2fa"))
        for _ in range(5):
            self.client.post(reverse("staff_2fa"), {"code": "000000"})
        self.assertContains(self.client.post(reverse("staff_2fa"), {"code": self.now_code()}), "Too many attempts")
        self.assertFalse(self.device().confirmed)

    def test_next_must_stay_on_this_site(self):
        self.client.get(reverse("staff_2fa"))
        r = self.client.post(reverse("staff_2fa") + "?next=https://evil.example/", {"code": self.now_code()})
        self.assertRedirects(r, reverse("admin_dashboard"))

    def test_non_staff_cannot_reach_the_setup_page(self):
        self.client.force_login(User.objects.create_user("mia", password="x"))
        self.assertEqual(self.client.get(reverse("staff_2fa")).status_code, 302)  # to the login page

    def test_reset_command_removes_the_device(self):
        from django.core.management import call_command

        self.enrol()
        call_command("reset_2fa", "boss")
        self.assertFalse(StaffDevice.objects.exists())

    @override_settings(STAFF_2FA_REQUIRED=False)
    def test_can_be_turned_off_for_development(self):
        self.assertEqual(self.client.get(reverse("admin_dashboard")).status_code, 200)


class PasswordResetTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("mia", password="old-pass-123", email="mia@example.com", email_verified=True)

    def ask(self, email="mia@example.com"):
        return self.client.post(reverse("password_reset"), {"email": email})

    def link(self):
        return next(w for w in mail.outbox[-1].body.split() if "/reset/" in w).replace("http://localhost:8000", "")

    def test_known_and_unknown_emails_get_the_same_answer_but_only_the_known_one_gets_mail(self):
        self.assertRedirects(self.ask(), reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("reset your password", mail.outbox[0].subject)
        self.assertRedirects(self.ask("nobody@example.com"), reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)

    def test_the_link_sets_a_new_password_once(self):
        self.ask()
        link = self.link()
        r = self.client.get(link, follow=True)
        self.client.post(r.redirect_chain[-1][0], {"new_password1": "Brand-new-pass-77", "new_password2": "Brand-new-pass-77"})
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Brand-new-pass-77"))
        self.assertContains(self.client.get(link, follow=True), "doesn't work")  # used links are dead

    def test_an_old_link_expires(self):
        self.ask()
        link = self.link()
        with mock.patch("django.contrib.auth.tokens.PasswordResetTokenGenerator._now", return_value=__import__("datetime").datetime.now() + timedelta(hours=2)):
            self.assertContains(self.client.get(link, follow=True), "doesn't work")

    def test_requests_are_limited_per_ip(self):
        for _ in range(5):
            self.ask()
        self.assertEqual(len(mail.outbox), 5)
        self.assertContains(self.ask(), "Too many attempts")
        self.assertEqual(len(mail.outbox), 5)

    def test_login_page_links_to_it_and_signup_needs_an_email(self):
        self.assertContains(self.client.get(reverse("login")), reverse("password_reset"))
        data = {"username": "zed", "first_name": "Z", "last_name": "Z", "email": "", "phone": "0918 555 1212", "role": "client", "birth_date": "2000-01-01", "agree": "on", "password1": "Str0ng-pass-99", "password2": "Str0ng-pass-99"}
        self.assertContains(self.client.post(reverse("signup"), data), "required")

    def test_people_without_an_email_can_add_one_on_their_profile(self):
        bare = User.objects.create_user("bo", password="x")
        self.client.force_login(bare)
        self.client.post(reverse("profile"), {"phone": "", "email": "bo@example.com"})
        bare.refresh_from_db()
        self.assertEqual(bare.email, "bo@example.com")


class EmailVerificationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("mia", password="x", email="mia@example.com", phone="+639170000011", phone_verified=True)
        self.client.force_login(self.user)

    def link(self):
        return next(w for w in mail.outbox[-1].body.split() if "/verify-email/" in w).replace("http://localhost:8000", "")

    def test_signup_sends_a_link_and_clicking_it_confirms(self):
        self.client.logout()
        data = {"username": "zed", "first_name": "Z", "last_name": "Z", "email": "zed@example.com", "phone": "0918 555 1212", "role": "client", "birth_date": "2000-01-01", "agree": "on", "password1": "Str0ng-pass-99", "password2": "Str0ng-pass-99"}
        self.client.post(reverse("signup"), data)
        zed = User.objects.get(username="zed")
        self.assertFalse(zed.email_verified)
        self.assertEqual(mail.outbox[-1].to, ["zed@example.com"])
        self.client.get(self.link())
        zed.refresh_from_db()
        self.assertTrue(zed.email_verified)

    def test_a_changed_email_needs_confirming_again_and_old_links_die(self):
        self.client.post(reverse("send_email_link"))
        old = self.link()
        self.client.post(reverse("profile"), {"phone": "", "email": "new@example.com"})
        self.user.refresh_from_db()
        self.assertFalse(self.user.email_verified)
        self.assertEqual(mail.outbox[-1].to, ["new@example.com"])
        self.assertContains(self.client.get(old, follow=True), "work any more")
        self.user.refresh_from_db()
        self.assertFalse(self.user.email_verified)
        self.client.get(self.link())
        self.user.refresh_from_db()
        self.assertTrue(self.user.email_verified)

    def test_garbage_and_expired_links_do_nothing(self):
        self.assertContains(self.client.get(reverse("verify_email", args=["nonsense"]), follow=True), "work any more")
        self.client.post(reverse("send_email_link"))
        with mock.patch("accounts.emailcheck.MAX_AGE", -1):
            self.assertContains(self.client.get(self.link(), follow=True), "work any more")
        self.user.refresh_from_db()
        self.assertFalse(self.user.email_verified)

    def test_resending_is_limited(self):
        for _ in range(6):
            self.client.post(reverse("send_email_link"))
        self.assertEqual(len(mail.outbox), 5)

    def test_password_reset_only_mails_confirmed_addresses(self):
        self.client.logout()
        self.client.post(reverse("password_reset"), {"email": "mia@example.com"})
        self.assertEqual(len(mail.outbox), 0)
        self.user.email_verified = True
        self.user.save()
        self.client.post(reverse("password_reset"), {"email": "mia@example.com"})
        self.assertEqual(len(mail.outbox), 1)

    def test_payouts_need_a_confirmed_email(self):
        from payments import ledger

        self.user.role = "provider"
        self.user.save()
        ledger.topup(self.user, 500)
        r = self.client.post(reverse("payments:wallet"), {"amount": "200", "pay_to": "GCash 0917"}, follow=True)
        self.assertContains(r, "Confirm your email")
        self.user.email_verified = True
        self.user.save()
        self.client.post(reverse("payments:wallet"), {"amount": "200", "pay_to": "GCash 0917"})
        self.assertEqual(Payout.objects.filter(provider=self.user).count(), 1)

    def test_banner_shows_until_confirmed(self):
        self.assertContains(self.client.get(reverse("bookings:mine")), "Confirm your email")
        self.user.email_verified = True
        self.user.save()
        self.assertNotContains(self.client.get(reverse("bookings:mine")), "Confirm your email")


class SemaphoreSenderTests(TestCase):
    def reply(self, body):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = body
        return mock.patch("urllib.request.urlopen", return_value=response)

    @override_settings(SEMAPHORE_API_KEY="key123", SEMAPHORE_SENDER="")
    def test_the_code_goes_in_the_otp_route_with_a_placeholder(self):
        from urllib.parse import parse_qs

        from . import sms_semaphore

        with self.reply(b'[{"message_id": 1, "status": "Queued"}]') as opened:
            sms_semaphore.send("+639171234567", "Extra Hand verification code: 123456. It expires in 10 minutes.")
        request = opened.call_args[0][0]
        sent = {k: v[0] for k, v in parse_qs(request.data.decode()).items()}
        self.assertEqual(request.full_url, "https://api.semaphore.co/api/v4/otp")
        self.assertEqual((sent["apikey"], sent["number"], sent["code"]), ("key123", "639171234567", "123456"))
        self.assertIn("{otp}", sent["message"])
        self.assertNotIn("123456", sent["message"])
        self.assertNotIn("sendername", sent)

    @override_settings(SEMAPHORE_API_KEY="key123", SEMAPHORE_SENDER="MyApp")
    def test_a_configured_sender_name_is_passed_on(self):
        from urllib.parse import parse_qs

        from . import sms_semaphore

        with self.reply(b'[{"status": "Queued"}]') as opened:
            sms_semaphore.send("+639171234567", "code 654321")
        self.assertEqual(parse_qs(opened.call_args[0][0].data.decode())["sendername"], ["MyApp"])

    @override_settings(SEMAPHORE_API_KEY="key123")
    def test_failures_raise_and_the_person_sees_a_friendly_message_not_a_server_error(self):
        from . import sms_semaphore

        with self.reply(b'[{"status": "Failed"}]'), self.assertRaises(sms_semaphore.SMSError):
            sms_semaphore.send("+639171234567", "code 123456")
        with mock.patch("urllib.request.urlopen", side_effect=OSError("down")), self.assertRaises(sms_semaphore.SMSError):
            sms_semaphore.send("+639171234567", "code 123456")
        user = User.objects.create_user("mia", password="x", phone="+639171234567")
        self.client.force_login(user)
        with override_settings(SMS_SENDER="accounts.sms_semaphore.send"), mock.patch("urllib.request.urlopen", side_effect=OSError("down")):
            r = self.client.post(reverse("verify_phone"), {"send": "1"}, follow=True)
        self.assertContains(r, "couldn")  # "We couldn't send the text right now"
        self.assertEqual(r.status_code, 200)


class DemoAndCronTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("mia", password="x", email="mia@example.com", phone="+639170000011")
        self.client.force_login(self.user)

    def test_demo_mode_shows_the_code_and_email_link_and_off_it_does_not(self):
        with override_settings(DEMO_MODE=True):
            r = self.client.post(reverse("verify_phone"), {"send": "1"}, follow=True)
            self.assertContains(r, "Demo mode: your code is ")
            self.assertContains(r, "Texts, emails and payments are simulated")
            code = r.content.decode().split("your code is ")[1][:6]
            self.client.post(reverse("verify_phone"), {"code": code})
            self.user.refresh_from_db()
            self.assertTrue(self.user.phone_verified)
            r = self.client.post(reverse("send_email_link"), follow=True)
            self.assertContains(r, 'href="http://localhost:8000/accounts/verify-email/')
            self.assertContains(r, "confirm your email</a>")
        User.objects.filter(pk=self.user.pk).update(phone_verified=False, phone_code_sent=None)
        self.user.refresh_from_db()
        r = self.client.post(reverse("verify_phone"), {"send": "1"}, follow=True)
        self.assertNotContains(r, "Demo mode")
        self.assertNotContains(r, "your code is")

    def test_cron_url_does_not_exist_without_a_secret_and_needs_it_with_one(self):
        anon = Client()
        self.assertEqual(anon.get("/cron/expire/?key=anything").status_code, 404)
        with override_settings(CRON_SECRET="s3cret-value"):
            self.assertEqual(anon.get("/cron/expire/").status_code, 403)
            self.assertEqual(anon.get("/cron/expire/?key=wrong").status_code, 403)
            ok = anon.get("/cron/expire/", HTTP_X_CRON_KEY="s3cret-value")
            self.assertContains(ok, "Expired 0 booking(s)")
            self.assertContains(anon.get("/cron/expire/?key=s3cret-value"), "Expired")

    def test_cron_locks_out_a_guesser(self):
        with override_settings(CRON_SECRET="s3cret-value"):
            anon = Client()
            for _ in range(10):
                anon.get("/cron/expire/?key=nope")
            self.assertEqual(anon.get("/cron/expire/?key=s3cret-value").status_code, 403)

    def test_cron_expires_stale_requests(self):
        from datetime import timedelta

        from django.utils import timezone

        from bookings.models import Booking

        with override_settings(CRON_SECRET="s3cret-value"):
            ann = User.objects.create_user("ann", password="x", role="provider")
            b = Booking(client=self.user, provider=ann, title="T", minutes=60, price=0, start=timezone.now() + timedelta(days=3), address="x")
            b.save()
            Booking.objects.filter(pk=b.pk).update(created=timezone.now() - timedelta(hours=25))
            Client().get("/cron/expire/?key=s3cret-value")
            b.refresh_from_db()
            self.assertEqual(b.status, "expired")


@override_settings(CODE_CHANNEL="email", SMS_SENDER="accounts.tests.fake_sms")
class EmailCodeTests(TestCase):
    """The demo sends the 6-digit code by email instead of SMS. The SMS path is covered by PhoneVerificationTests and SemaphoreSenderTests."""

    def setUp(self):
        SENT.clear()
        self.user = User.objects.create_user("mia2", password="x", email="mia2@example.com", phone="+639171234599")
        self.client.force_login(self.user)

    def test_the_code_is_emailed_not_texted_and_it_verifies(self):
        r = self.client.post(reverse("verify_phone"), {"send": "1"}, follow=True)
        self.assertContains(r, "We emailed a code to mia2@example.com")
        self.assertEqual(SENT, [])
        self.assertEqual([m.to for m in mail.outbox], [["mia2@example.com"]])
        code = re.search(r"\b(\d{6})\b", mail.outbox[0].body).group(1)
        self.client.post(reverse("verify_phone"), {"code": code})
        self.user.refresh_from_db()
        self.assertTrue(self.user.phone_verified)

    def test_no_email_address_means_no_code(self):
        User.objects.filter(pk=self.user.pk).update(email="")
        r = self.client.post(reverse("verify_phone"), {"send": "1"}, follow=True)
        self.assertContains(r, "Add your email address on your profile first.")
        self.assertEqual((mail.outbox, SENT), ([], []))

    def test_a_mail_failure_is_a_friendly_message_not_a_server_error(self):
        with mock.patch("accounts.phone.send_mail", side_effect=OSError("down")):
            r = self.client.post(reverse("verify_phone"), {"send": "1"}, follow=True)
        self.assertContains(r, "We couldn&#x27;t send the code right now")

    def test_demo_shows_the_code_on_screen_only_while_no_real_email_is_configured(self):
        with override_settings(DEMO_MODE=True, EMAIL_LIVE=False):
            self.assertContains(self.client.post(reverse("verify_phone"), {"send": "1"}, follow=True), "Demo mode: your code is ")
        User.objects.filter(pk=self.user.pk).update(phone_code_sent=None)
        with override_settings(DEMO_MODE=True, EMAIL_LIVE=True):
            r = self.client.post(reverse("verify_phone"), {"send": "1"}, follow=True)
        self.assertContains(r, "We emailed a code")
        self.assertNotContains(r, "your code is")
        self.assertContains(r, "sent by email")


class BrevoBackendTests(TestCase):
    def message(self):
        return EmailMessage("Hi", "Body text", "Extra Hand <hello@example.com>", ["a@example.com"])

    @override_settings(BREVO_API_KEY="secret-key")
    def test_posts_the_message_to_brevo_with_the_key(self):
        with mock.patch("urllib.request.urlopen") as op:
            sent = BrevoBackend().send_messages([self.message()])
        request = op.call_args.args[0]
        self.assertEqual((sent, request.full_url, request.get_header("Api-key")), (1, "https://api.brevo.com/v3/smtp/email", "secret-key"))
        self.assertEqual(json.loads(request.data), {"sender": {"email": "hello@example.com", "name": "Extra Hand"}, "to": [{"email": "a@example.com"}], "subject": "Hi", "textContent": "Body text"})

    @override_settings(BREVO_API_KEY="secret-key")
    def test_a_failure_raises_unless_silenced(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("down")):
            with self.assertRaises(OSError):
                BrevoBackend().send_messages([self.message()])
            self.assertEqual(BrevoBackend(fail_silently=True).send_messages([self.message()]), 0)


def picture(fmt="PNG", size=(40, 20)):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", size, "red").save(buf, fmt)
    return SimpleUploadedFile("me." + fmt.lower(), buf.getvalue())


MEDIA_TMP = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=MEDIA_TMP)
class AvatarTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA_TMP, ignore_errors=True)

    def setUp(self):
        self.user = User.objects.create_user("mia", password="x", first_name="Mia", last_name="Cruz")
        self.client.force_login(self.user)

    def upload(self, f):
        return self.client.post(reverse("profile"), {"phone": "", "email": "", "avatar": f})

    def test_picture_is_saved_as_a_small_square(self):
        from PIL import Image

        self.assertRedirects(self.upload(picture()), reverse("profile"))
        self.user.refresh_from_db()
        with Image.open(self.user.avatar.path) as img:
            self.assertEqual((img.format, img.size), ("JPEG", (256, 256)))

    def test_other_formats_and_non_images_are_refused(self):
        self.assertContains(self.upload(picture("GIF")), "Use a JPG or PNG photo.")
        self.assertContains(self.upload(SimpleUploadedFile("x.png", b"not an image")), "valid image")
        self.user.refresh_from_db()
        self.assertFalse(self.user.avatar)

    def test_new_picture_replaces_the_old_file_and_remove_deletes_it(self):
        self.upload(picture())
        self.user.refresh_from_db()
        old = self.user.avatar.path
        self.upload(picture())
        self.user.refresh_from_db()
        self.assertNotEqual(old, self.user.avatar.path)
        self.assertFalse(os.path.exists(old))
        path = self.user.avatar.path
        self.client.post(reverse("profile"), {"phone": "", "email": "", "remove_avatar": "on"})
        self.user.refresh_from_db()
        self.assertFalse(self.user.avatar)
        self.assertFalse(os.path.exists(path))

    def test_deleting_the_account_deletes_the_picture(self):
        from . import privacy

        self.upload(picture())
        self.user.refresh_from_db()
        path = self.user.avatar.path
        privacy.anonymise(self.user)
        self.assertFalse(os.path.exists(path))

    def test_initials_stand_in_for_a_missing_picture(self):
        self.assertEqual(self.user.initials, "MC")
        self.assertEqual(User(username="zed").initials, "ZE")
        self.assertContains(self.client.get(reverse("profile")), ">MC<")

    def test_provider_page_is_public_only_for_approved_providers(self):
        ana = User.objects.create_user("ana", password="x", role="provider")
        profile = ProviderProfile.objects.create(user=ana, bio="I fold laundry.")
        self.assertEqual(self.client.get(reverse("provider", args=[ana.pk])).status_code, 404)  # not approved yet
        profile.approved = True
        profile.save()
        self.assertContains(self.client.get(reverse("provider", args=[ana.pk])), "I fold laundry.")
        self.assertEqual(self.client.get(reverse("provider", args=[self.user.pk])).status_code, 404)  # a client has no public page

    def test_top_bar_has_the_account_menu(self):
        r = self.client.get(reverse("search"))
        self.assertContains(r, "Your account menu")
        self.assertContains(r, 'aria-current="page"')


    # --- moderation: a new picture is hidden from other people until staff approve it
    def staff_client(self):
        boss = User.objects.create_user("boss", password="x", is_staff=True)
        c = Client()
        c.force_login(boss)
        session = c.session
        session[twofa.SESSION_KEY] = timezone.now().timestamp()
        session.save()
        return c

    def test_new_picture_waits_for_approval_and_only_its_owner_sees_it(self):
        self.upload(picture())
        self.user.refresh_from_db()
        self.assertFalse(self.user.avatar_approved)
        self.assertContains(self.client.get(reverse("profile")), self.user.avatar.url)  # the owner sees it, with a note
        self.assertContains(self.client.get(reverse("profile")), "waiting for review")
        ana = User.objects.create_user("ana", password="x", role="provider", first_name="Ana", last_name="Lim")
        ProviderProfile.objects.create(user=ana, approved=True)
        self.client.force_login(ana)
        self.upload(picture())  # ana is a provider; another viewer must not get her pending picture either
        ana.refresh_from_db()
        self.client.force_login(self.user)
        self.assertNotContains(self.client.get(reverse("provider", args=[ana.pk])), ana.avatar.url)

    def test_staff_pictures_need_no_approval(self):
        self.user.is_staff = True
        self.user.save()
        self.upload(picture())
        self.user.refresh_from_db()
        self.assertTrue(self.user.avatar_approved)

    def test_staff_approve_and_reject(self):
        self.upload(picture())
        self.user.refresh_from_db()
        staff = self.staff_client()
        self.assertContains(staff.get(reverse("admin_dashboard")), "Profile pictures to review")
        staff.post(reverse("review_picture", args=[self.user.pk, "approve"]))
        self.user.refresh_from_db()
        self.assertTrue(self.user.avatar_approved)
        self.assertTrue(self.user.notifications.filter(text__contains="approved").exists())
        path = self.user.avatar.path
        staff.post(reverse("review_picture", args=[self.user.pk, "reject"]))  # also removes an approved picture
        self.user.refresh_from_db()
        self.assertFalse(self.user.avatar)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(list(AuditEntry.objects.filter(action__startswith="picture.").values_list("action", flat=True).order_by("pk")), ["picture.approve", "picture.reject"])

    def test_only_staff_can_moderate(self):
        self.upload(picture())
        self.client.post(reverse("review_picture", args=[self.user.pk, "approve"]))
        self.user.refresh_from_db()
        self.assertFalse(self.user.avatar_approved)


class AdminTrendTests(TestCase):
    def test_trend_counts_this_month_and_dashboard_renders_chart(self):
        from .reports import monthly_trend
        rows = monthly_trend()
        self.assertEqual(len(rows), 6)
        self.assertEqual([r["bookings"] for r in rows], [0] * 6)
        staff = User.objects.create_user("boss", password="pw12345!x", is_staff=True, role="client")
        self.client.force_login(staff)
        s = self.client.session
        s["staff_2fa_at"] = timezone.now().timestamp()
        s.save()
        r = self.client.get(reverse("admin_dashboard"))
        self.assertContains(r, "Bookings made, last 6 months")
        self.assertContains(r, "Platform fees, last 6 months")


@override_settings(CODE_CHANNEL="app")
class AuthenticatorAppCodeTests(TestCase):
    """CODE_CHANNEL=app: the account is verified by a code from Google Authenticator (or any TOTP app); nothing is emailed or texted."""

    def setUp(self):
        self.user = User.objects.create_user("app1", password="x", email="a@example.com", phone="+639171234555")
        self.client.force_login(self.user)

    def code(self):
        from .models import StaffDevice
        return twofa.code_at(StaffDevice.objects.get(user=self.user).secret, int(__import__("time").time() // 30))

    def test_page_shows_setup_key_and_a_right_code_verifies(self):
        r = self.client.get(reverse("verify_phone"))
        self.assertContains(r, "Enter a setup key")
        self.assertEqual(mail.outbox, [])
        self.client.post(reverse("verify_phone"), {"code": self.code()})
        self.user.refresh_from_db()
        self.assertTrue(self.user.phone_verified)

    def test_wrong_code_does_not_verify(self):
        self.client.get(reverse("verify_phone"))
        self.client.post(reverse("verify_phone"), {"code": "000000"})
        self.user.refresh_from_db()
        self.assertFalse(self.user.phone_verified)

    def test_number_already_verified_elsewhere_is_refused(self):
        User.objects.create_user("other", password="x", phone="+639171234555", phone_verified=True)
        self.client.get(reverse("verify_phone"))
        self.client.post(reverse("verify_phone"), {"code": self.code()})
        self.user.refresh_from_db()
        self.assertFalse(self.user.phone_verified)

    def test_too_many_wrong_codes_are_throttled(self):
        self.client.get(reverse("verify_phone"))
        for _ in range(6):
            self.client.post(reverse("verify_phone"), {"code": "000000"})
        self.client.post(reverse("verify_phone"), {"code": self.code()})
        self.user.refresh_from_db()
        self.assertFalse(self.user.phone_verified)
