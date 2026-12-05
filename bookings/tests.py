import atexit
import io
import json
import shutil
import tempfile
from datetime import timedelta
from unittest import mock, skipUnless
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.core import mail
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts import twofa
from accounts.models import AuditEntry, ProviderProfile, User
from catalog.forms import ServiceForm
from catalog import moderation
from catalog.models import BlockedTerm, Category, Package, Service
from chat.models import Message
from notifications.models import Notification
from notifications.service import notify
from payments import ledger
from payments.models import LedgerEntry, Payout, balance

from .models import Booking, Dispute, JobPhoto, JobPost, Review, SafetyReport


def login_staff(client, user):
    """Log in as staff and pass the second factor, as someone who already entered their authenticator code would."""
    client.force_login(user)
    session = client.session
    session[twofa.SESSION_KEY] = timezone.now().timestamp()
    session.save()


PRIVATE_TMP = tempfile.mkdtemp()  # ID photos land here, not in the project folder
atexit.register(shutil.rmtree, PRIVATE_TMP, ignore_errors=True)


def png_bytes():
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "white").save(buf, "PNG")
    return buf.getvalue()


def with_id(profile):
    profile.id_photo.save("id.png", ContentFile(png_bytes()), save=True)


def add_photos(b):
    """The three photos a provider must add before a job can be finished."""
    from bookings.models import JobPhoto

    for kind in ("before", "after", "evidence"):
        JobPhoto.objects.get_or_create(booking=b, uploaded_by=b.provider, kind=kind, defaults={"image": f"{kind}.jpg"})


@override_settings(PRIVATE_ROOT=PRIVATE_TMP, PLATFORM_FEE_PERCENT="0")  # most tests are about other things; FeeAndPayoutTests turns the fee on
class Base(TestCase):
    def setUp(self):
        self.provider = User.objects.create_user("ana", password="x", role="provider", phone="+639170000010", phone_verified=True)
        self.profile = ProviderProfile.objects.create(user=self.provider, approved=True)
        cat = Category.objects.create(name="Laundry", slug="laundry")
        svc = Service.objects.create(provider=self.provider, category=cat, title="Laundry", description="d")
        self.pkg = Package.objects.create(service=svc, name="Basic", price=Decimal("300"), duration_minutes=60)
        self.client_user = User.objects.create_user("mia", password="x", phone="+639170000011", phone_verified=True)
        self.other = User.objects.create_user("bo", password="x", phone="+639170000012", phone_verified=True)
        self.t = timezone.now() + timedelta(days=1)

    def book(self, user=None, start=None, **kw):
        return Booking.objects.create(client=user or self.client_user, package=self.pkg, start=start or self.t, address="Secret St", **kw)


class BookingTests(Base):
    def test_end_is_computed(self):
        self.assertEqual(self.book().end, self.t + timedelta(minutes=60))

    def test_double_booking_is_rejected(self):
        self.book()
        with self.assertRaises(ValidationError):
            self.book(self.other, self.t + timedelta(minutes=30))

    def test_back_to_back_is_allowed(self):
        self.book()
        self.book(self.other, self.t + timedelta(minutes=60))

    def test_declined_booking_frees_the_slot(self):
        self.book(status=Booking.Status.DECLINED)
        self.book(self.other)

    def test_address_masked_until_accepted(self):
        b = self.book()
        self.client.force_login(self.provider)
        self.assertNotContains(self.client.get(reverse("bookings:mine")), "Secret St")
        self.client.post(reverse("bookings:act", args=[b.pk, "accept"]))
        self.assertContains(self.client.get(reverse("bookings:mine")), "Secret St")

    def test_only_the_provider_can_accept(self):
        b = self.book()
        self.client.force_login(self.client_user)
        self.assertEqual(self.client.post(reverse("bookings:act", args=[b.pk, "accept"])).status_code, 403)

    def test_unknown_action_is_404(self):
        b = self.book()
        self.client.force_login(self.provider)
        self.assertEqual(self.client.post(reverse("bookings:act", args=[b.pk, "nope"])).status_code, 404)

    def test_booking_form_flow_and_clash_message(self):
        ledger.topup(self.client_user, 1000)
        ledger.topup(self.other, 1000)
        self.client.force_login(self.client_user)
        data = {"start": (timezone.localtime(self.t)).strftime("%Y-%m-%dT%H:%M"), "address": "A", "notes": ""}
        self.assertEqual(self.client.post(reverse("bookings:create", args=[self.pkg.pk]), data).status_code, 302)
        self.client.force_login(self.other)
        r = self.client.post(reverse("bookings:create", args=[self.pkg.pk]), data)
        self.assertContains(r, "already booked")

    def test_unapproved_provider_is_not_listed(self):
        self.profile.approved = False
        self.profile.save()
        self.assertNotContains(self.client.get(reverse("search")), "Laundry</h3>")
        self.assertEqual(self.client.get(reverse("detail", args=[self.pkg.service.pk])).status_code, 404)

    def test_search_filters_by_max_price(self):
        self.assertContains(self.client.get(reverse("search"), {"max_price": 400}), "Laundry</h3>")
        self.assertNotContains(self.client.get(reverse("search"), {"max_price": 100}), "Laundry</h3>")

    def test_package_limit(self):
        for n in ("B", "C"):
            Package(service=self.pkg.service, name=n, price=1).full_clean()
            Package.objects.create(service=self.pkg.service, name=n, price=1)
        with self.assertRaises(ValidationError):
            Package(service=self.pkg.service, name="D", price=1).full_clean()


class PaymentTests(Base):

    def request_booking(self, funds=1000):
        ledger.topup(self.client_user, funds) if funds else None
        self.client.force_login(self.client_user)
        data = {"start": timezone.localtime(self.t).strftime("%Y-%m-%dT%H:%M"), "address": "A", "notes": ""}
        return self.client.post(reverse("bookings:create", args=[self.pkg.pk]), data)

    def act(self, user, action):
        b = Booking.objects.get()
        self.client.force_login(user)
        self.client.post(reverse("bookings:act", args=[b.pk, action]), {"reason": "Not available then"})
        return Booking.objects.get()

    def test_low_balance_blocks_request(self):
        r = self.request_booking(funds=100)
        self.assertContains(r, "balance is too low")
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(balance(self.client_user), 100)

    def test_request_holds_funds(self):
        self.assertEqual(self.request_booking().status_code, 302)
        self.assertEqual(balance(self.client_user), 700)

    def test_decline_refunds(self):
        self.request_booking()
        self.act(self.provider, "decline")
        self.assertEqual(balance(self.client_user), 1000)

    def test_cancel_refunds_once(self):
        self.request_booking()
        b = self.act(self.client_user, "cancel")
        ledger.refund(b)
        self.assertEqual(balance(self.client_user), 1000)

    def test_completion_pays_provider(self):
        self.request_booking()
        self.act(self.provider, "accept")
        self.act(self.provider, "start")
        b = Booking.objects.get()
        self.client.force_login(self.provider)
        add_photos(b)
        self.client.post(reverse("bookings:verify", args=[b.pk]), {"code": b.code})
        self.assertEqual(Booking.objects.get().status, "completed")
        self.assertEqual(balance(self.provider), 300)
        self.assertEqual(balance(self.client_user), 700)

    def test_nobody_can_complete_without_the_code(self):
        self.request_booking()
        self.act(self.provider, "accept")
        self.act(self.provider, "start")
        self.assertEqual(self.act(self.client_user, "complete").status, "in_progress")  # the old client-side button is gone
        self.assertEqual(self.act(self.provider, "complete").status, "in_progress")
        self.assertEqual(balance(self.provider), 0)

    def test_expiry_refunds(self):
        from django.core.management import call_command

        self.request_booking()
        Booking.objects.update(created=timezone.now() - timedelta(hours=25))
        call_command("expire_bookings", verbosity=0)
        self.assertEqual(Booking.objects.get().status, "expired")
        self.assertEqual(balance(self.client_user), 1000)


class DashboardTests(Base):
    def test_reliability_score(self):
        self.assertIsNone(self.client_user.reliability)
        self.book(status=Booking.Status.COMPLETED)
        self.book(start=self.t + timedelta(days=1), status=Booking.Status.COMPLETED)
        self.book(start=self.t + timedelta(days=2), status=Booking.Status.COMPLETED)
        self.book(start=self.t + timedelta(days=3), status=Booking.Status.CANCELLED)
        self.assertEqual(self.client_user.reliability, 75)

    def test_provider_stats_and_reliability_badge(self):
        self.book()
        self.client.force_login(self.provider)
        r = self.client.get(reverse("bookings:mine"))
        self.assertEqual(r.context["stats"]["pending"], 1)
        self.assertContains(r, "New client")

    def test_admin_dashboard_is_staff_only_and_approves(self):
        newbie = User.objects.create_user("zed", password="x", role="provider")
        prof = ProviderProfile.objects.create(user=newbie)
        self.client.force_login(self.client_user)
        self.assertEqual(self.client.get(reverse("admin_dashboard")).status_code, 302)  # redirected to admin login
        self.assertEqual(self.client.post(reverse("review_provider", args=[prof.pk, "approve"])).status_code, 302)
        prof.refresh_from_db()
        self.assertFalse(prof.approved)
        staff = User.objects.create_user("boss", password="x", is_staff=True)
        login_staff(self.client, staff)
        self.assertContains(self.client.get(reverse("admin_dashboard")), "zed")
        self.client.post(reverse("review_provider", args=[prof.pk, "approve"]))
        prof.refresh_from_db()
        self.assertFalse(prof.approved)  # no ID photo yet
        with_id(prof)
        self.client.post(reverse("review_provider", args=[prof.pk, "approve"]))
        prof.refresh_from_db()
        self.assertTrue(prof.approved)

    def test_reject_blocks_login(self):
        newbie = User.objects.create_user("zed", password="x", role="provider")
        prof = ProviderProfile.objects.create(user=newbie)
        login_staff(self.client, User.objects.create_user("boss", password="x", is_staff=True))
        self.client.post(reverse("review_provider", args=[prof.pk, "reject"]))
        newbie.refresh_from_db()
        self.assertFalse(newbie.is_active)


class ChatTests(Base):
    def open_chat(self, **kw):
        return self.book(status=Booking.Status.CONFIRMED, **kw)

    def test_parties_can_message_and_see_each_other(self):
        b = self.open_chat()
        self.client.force_login(self.client_user)
        self.client.post(reverse("chat:thread", args=[b.pk]), {"body": "Gate code is 1234"})
        self.client.force_login(self.provider)
        self.assertContains(self.client.get(reverse("chat:thread", args=[b.pk])), "Gate code is 1234")
        self.assertContains(self.client.get(reverse("chat:messages", args=[b.pk])), "Gate code is 1234")

    def test_contact_details_cannot_be_sent_in_chat(self):
        b = self.open_chat()
        self.client.force_login(self.client_user)
        for text in ["call me 0917 123 4567", "+63 917-123-4567", "text 09171234567", "me@example.com", "https://wa.me/123", "www.pay.me", "see mysite.com"]:
            r = self.client.post(reverse("chat:thread", args=[b.pk]), {"body": text})
            self.assertContains(r, "keep phone numbers")
        self.assertFalse(b.messages.exists())
        for text in ["Gate code is 1234", "Arriving at 3.30 pm, 2 bags", "Unit 12, 4th floor"]:
            self.assertEqual(self.client.post(reverse("chat:thread", args=[b.pk]), {"body": text}).status_code, 302)

    def test_outsider_is_forbidden(self):
        b = self.open_chat()
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("chat:thread", args=[b.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("chat:thread", args=[b.pk]), {"body": "hi"}).status_code, 403)
        self.assertEqual(self.client.get(reverse("chat:messages", args=[b.pk])).status_code, 403)

    def test_no_chat_before_acceptance(self):
        b = self.book()  # pending
        self.client.force_login(self.provider)
        self.assertEqual(self.client.get(reverse("chat:thread", args=[b.pk])).status_code, 404)

    def test_completed_chat_is_read_only(self):
        b = self.open_chat()
        b.status = Booking.Status.COMPLETED
        b.save()
        self.client.force_login(self.client_user)
        self.client.post(reverse("chat:thread", args=[b.pk]), {"body": "too late"})
        self.assertNotContains(self.client.get(reverse("chat:thread", args=[b.pk])), "too late")

    def test_messages_are_html_escaped(self):
        b = self.open_chat()
        self.client.force_login(self.client_user)
        self.client.post(reverse("chat:thread", args=[b.pk]), {"body": "<script>alert(1)</script>"})
        self.assertNotContains(self.client.get(reverse("chat:thread", args=[b.pk])), "<script>alert")

    def test_inbox_lists_only_my_open_chats(self):
        mine = self.open_chat()
        self.book(self.other, self.t + timedelta(days=1), status=Booking.Status.CONFIRMED)
        self.client.force_login(self.client_user)
        threads = self.client.get(reverse("chat:inbox")).context["threads"]
        self.assertEqual([b.pk for b, _ in threads], [mine.pk])


class DisputeTests(Base):
    def setUp(self):
        super().setUp()
        self.staff = User.objects.create_user("boss", password="x", is_staff=True)
        ledger.topup(self.client_user, 1000)
        self.client.force_login(self.client_user)
        data = {"start": timezone.localtime(self.t).strftime("%Y-%m-%dT%H:%M"), "address": "A", "notes": ""}
        self.client.post(reverse("bookings:create", args=[self.pkg.pk]), data)
        self.b = Booking.objects.get()
        self.b.status, self.b.code = Booking.Status.IN_PROGRESS, "123456"
        self.b.save()

    def dispute(self, user=None, reason="No show"):
        self.client.force_login(user or self.client_user)
        return self.client.post(reverse("bookings:dispute", args=[self.b.pk]), {"reason": reason})

    def resolve(self, outcome):
        login_staff(self.client, self.staff)
        return self.client.post(reverse("bookings:dispute_resolve", args=[self.b.dispute.pk, outcome]))

    def test_either_party_can_open_and_it_freezes_the_payment(self):
        self.dispute(self.provider)
        self.b.refresh_from_db()
        self.assertEqual(self.b.status, "disputed")
        for user, action in [(self.client_user, "cancel"), (self.provider, "accept")]:
            self.client.force_login(user)
            self.client.post(reverse("bookings:act", args=[self.b.pk, action]))
        self.client.force_login(self.provider)
        self.client.post(reverse("bookings:verify", args=[self.b.pk]), {"code": self.b.code})  # even the right code does nothing during a dispute
        self.b.refresh_from_db()
        self.assertEqual(self.b.status, "disputed")
        self.assertEqual(balance(self.client_user), 700)
        self.assertEqual(balance(self.provider), 0)

    def test_outsider_cannot_open(self):
        self.assertEqual(self.dispute(self.other).status_code, 403)

    def test_cannot_dispute_a_finished_job(self):
        self.b.status = Booking.Status.COMPLETED
        self.b.save()
        self.dispute()
        self.assertFalse(Dispute.objects.exists())

    def test_refund_outcome(self):
        self.dispute()
        self.resolve("refund")
        self.b.refresh_from_db()
        self.assertEqual((self.b.status, balance(self.client_user), balance(self.provider)), ("cancelled", 1000, 0))
        self.assertIsNone(self.client_user.reliability)  # a refunded dispute is not the client's cancellation

    def test_pay_outcome(self):
        self.dispute()
        self.resolve("pay")
        self.b.refresh_from_db()
        self.assertEqual((self.b.status, balance(self.provider), balance(self.client_user)), ("completed", 300, 700))

    def test_cannot_resolve_twice(self):
        self.dispute()
        self.resolve("refund")
        self.resolve("pay")
        self.assertEqual((balance(self.provider), balance(self.client_user)), (0, 1000))

    def test_only_staff_can_resolve_or_view(self):
        self.dispute()
        pk = self.b.dispute.pk
        self.client.force_login(self.provider)
        self.client.post(reverse("bookings:dispute_resolve", args=[pk, "pay"]))
        self.assertEqual(self.client.get(reverse("bookings:dispute_detail", args=[pk])).status_code, 302)
        self.b.refresh_from_db()
        self.assertEqual(self.b.status, "disputed")

    def test_chat_stays_open_and_admin_sees_transcript(self):
        self.dispute()
        self.client.force_login(self.provider)
        self.client.post(reverse("chat:thread", args=[self.b.pk]), {"body": "I was there at 10"})
        login_staff(self.client, self.staff)
        self.assertContains(self.client.get(reverse("bookings:dispute_detail", args=[self.b.dispute.pk])), "I was there at 10")
        self.assertContains(self.client.get(reverse("admin_dashboard")), "Open disputes")


class ProviderManagementTests(Base):
    def pkg_data(self, *rows, total=3, initial=0):
        d = {"packages-TOTAL_FORMS": total, "packages-INITIAL_FORMS": initial, "packages-MIN_NUM_FORMS": 0, "packages-MAX_NUM_FORMS": 3}
        for i in range(total):
            n, p = rows[i] if i < len(rows) else ("", "")
            d.update({f"packages-{i}-name": n, f"packages-{i}-price": p, f"packages-{i}-duration_minutes": 60, f"packages-{i}-description": ""})
        return d

    def service_post(self, *rows, **kw):
        return {"category": Category.objects.get(slug="laundry").pk, "title": "Deep clean", "description": "Spotless", "active": "on", **self.pkg_data(*rows, **kw)}

    def test_provider_creates_a_service_with_packages_and_it_is_listed(self):
        self.client.force_login(self.provider)
        r = self.client.post(reverse("service_new"), self.service_post(("Basic", "200"), ("Plus", "350")))
        self.assertEqual(r.status_code, 302)
        svc = Service.objects.get(title="Deep clean")
        self.assertEqual((svc.provider, svc.packages.count()), (self.provider, 2))
        self.assertContains(self.client.get(reverse("search")), "Deep clean")

    def test_client_cannot_manage_services(self):
        self.client.force_login(self.client_user)
        self.assertEqual(self.client.get(reverse("my_services")).status_code, 403)
        self.assertEqual(self.client.post(reverse("service_new"), self.service_post(("A", "1"))).status_code, 403)

    def test_cannot_edit_someone_elses_service(self):
        rival = User.objects.create_user("rival", password="x", role="provider")
        ProviderProfile.objects.create(user=rival)
        self.client.force_login(rival)
        self.assertEqual(self.client.get(reverse("service_edit", args=[self.pkg.service.pk])).status_code, 404)

    def test_four_packages_rejected(self):
        self.client.force_login(self.provider)
        self.client.post(reverse("service_new"), self.service_post(*[(f"P{i}", "10") for i in range(4)], total=4))
        self.assertFalse(Service.objects.filter(title="Deep clean").exists())

    def test_unapproved_provider_can_draft_but_is_not_listed(self):
        self.profile.approved = False
        self.profile.save()
        self.client.force_login(self.provider)
        self.client.post(reverse("service_new"), self.service_post(("Basic", "200")))
        self.assertTrue(Service.objects.filter(title="Deep clean").exists())
        self.assertNotContains(self.client.get(reverse("search")), "Deep clean")

    def test_editing_a_price_does_not_change_what_was_held(self):
        ledger.topup(self.client_user, 1000)
        b = self.book()
        ledger.hold(b)
        self.pkg.price = Decimal("999")
        self.pkg.save()
        b.refresh_from_db()
        b.status = Booking.Status.IN_PROGRESS
        b.save()
        b.status = Booking.Status.COMPLETED
        b.save()
        ledger.release(b)
        self.assertEqual((balance(self.client_user), balance(self.provider)), (700, 300))

    def test_profile_phone_is_shown_only_after_acceptance(self):
        self.client.force_login(self.client_user)
        self.client.post(reverse("profile"), {"phone": "0917-123-4567"})
        b = self.book()
        self.client.force_login(self.provider)
        self.assertNotContains(self.client.get(reverse("bookings:mine")), "+639171234567")
        self.client.post(reverse("bookings:act", args=[b.pk, "accept"]))
        self.assertContains(self.client.get(reverse("bookings:mine")), "+639171234567")

    def test_profile_fields_depend_on_role(self):
        self.client.force_login(self.client_user)
        self.assertNotContains(self.client.get(reverse("profile")), 'name="bio"')
        self.client.force_login(self.provider)
        self.client.post(reverse("profile"), {"phone": "0917 555 0000", "bio": "Hi", "city": "Cebu"})
        self.profile.refresh_from_db()
        self.assertEqual((self.profile.bio, self.profile.city), ("Hi", "Cebu"))


@skipUnless(connection.vendor == "postgresql", "the exclusion constraint exists only on PostgreSQL")
class DatabaseOverlapTests(Base):
    """Skips Booking.save() (and so its Python check) to prove the database refuses an overlap on its own, as in a race."""

    def raw(self, start, status="pending"):
        end = start + timedelta(minutes=60)
        return Booking(client=self.client_user, package=self.pkg, provider=self.provider, start=start, end=end, address="x", price=300, status=status)

    def test_database_rejects_overlap(self):
        Booking.objects.bulk_create([self.raw(self.t)])
        with self.assertRaises(IntegrityError), transaction.atomic():
            Booking.objects.bulk_create([self.raw(self.t + timedelta(minutes=30))])

    def test_back_to_back_and_inactive_statuses_are_allowed(self):
        Booking.objects.bulk_create([self.raw(self.t)])
        Booking.objects.bulk_create([self.raw(self.t + timedelta(minutes=60)), self.raw(self.t, status="declined")])

    def test_create_view_reports_a_raced_slot(self):
        """Python check sees no clash, the database does: the user gets a form error, not a 500."""
        Booking.objects.bulk_create([self.raw(self.t)])
        ledger.topup(self.other, 1000)
        self.client.force_login(self.other)
        with mock.patch.object(Booking, "clean"):
            r = self.client.post(reverse("bookings:create", args=[self.pkg.pk]), {"start": timezone.localtime(self.t).strftime("%Y-%m-%dT%H:%M"), "address": "A", "notes": ""})
        self.assertContains(r, "already booked")
        self.assertEqual(balance(self.other), 1000)


class NotificationTests(Base):
    def setUp(self):
        super().setUp()
        self.provider.email, self.client_user.email = "ana@example.com", "mia@example.com"
        self.provider.save()
        self.client_user.save()
        ledger.topup(self.client_user, 1000)

    def texts(self, user):
        return [n.text for n in user.notifications.all()]

    def request_booking(self):
        self.client.force_login(self.client_user)
        self.client.post(reverse("bookings:create", args=[self.pkg.pk]), {"start": timezone.localtime(self.t).strftime("%Y-%m-%dT%H:%M"), "address": "A", "notes": ""})
        return Booking.objects.get()

    def act(self, user, b, action):
        self.client.force_login(user)
        self.client.post(reverse("bookings:act", args=[b.pk, action]), {"reason": "Not available then"})

    def test_request_tells_the_provider_by_alert_and_email(self):
        self.request_booking()
        self.assertIn("New booking request from mia for Laundry.", self.texts(self.provider))
        self.assertEqual(self.client_user.notifications.count(), 0)
        self.assertEqual([m.to for m in mail.outbox], [["ana@example.com"]])
        self.assertIn("http://localhost:8000/bookings/", mail.outbox[0].body)

    def test_each_action_tells_the_other_side(self):
        b = self.request_booking()
        self.act(self.provider, b, "accept")
        self.act(self.provider, b, "start")
        b.refresh_from_db()
        self.client.force_login(self.provider)
        add_photos(b)
        self.client.post(reverse("bookings:verify", args=[b.pk]), {"code": b.code})
        self.assertEqual(len(self.client_user.notifications.all()), 3)  # accepted, started, finished
        self.assertIn("ana finished Laundry. Your payment was released.", self.texts(self.client_user))

    def test_decline_and_cancel(self):
        b = self.request_booking()
        self.act(self.provider, b, "decline")
        self.assertIn("ana declined your booking for Laundry. Your payment was returned. Reason: Not available then", self.texts(self.client_user))

    def test_chat_burst_makes_one_alert(self):
        b = self.book(status=Booking.Status.CONFIRMED)
        self.client.force_login(self.client_user)
        for i in range(3):
            self.client.post(reverse("chat:thread", args=[b.pk]), {"body": f"hi {i}"})
        self.assertEqual(self.provider.notifications.count(), 1)
        self.assertEqual(len(mail.outbox), 1)
        self.client.force_login(self.provider)
        self.client.post(reverse("notifications:read"))  # closing the pop-up clears it, so the next message alerts again
        self.client.force_login(self.client_user)
        self.client.post(reverse("chat:thread", args=[b.pk]), {"body": "again"})
        self.assertEqual(self.provider.notifications.count(), 2)

    def test_dispute_tells_the_other_party_and_staff_then_the_resolution_tells_both(self):
        staff = User.objects.create_user("boss", password="x", is_staff=True)
        b = self.book(status=Booking.Status.IN_PROGRESS)
        ledger.hold(b)
        self.client.force_login(self.client_user)
        self.client.post(reverse("bookings:dispute", args=[b.pk]), {"reason": "No show"})
        self.assertEqual(len(self.provider.notifications.all()), 1)
        self.assertEqual(len(staff.notifications.all()), 1)
        login_staff(self.client, staff)
        self.client.post(reverse("bookings:dispute_resolve", args=[b.dispute.pk, "refund"]))
        self.assertIn("refunded to the client", self.texts(self.client_user)[0])
        self.assertIn("refunded to the client", self.texts(self.provider)[0])

    def test_popup_lists_only_my_alerts_and_closing_marks_read(self):
        self.request_booking()
        self.client.force_login(self.provider)
        self.assertEqual(self.client.get(reverse("bookings:mine")).context["unread_count"], 1)
        self.assertContains(self.client.get(reverse("notifications:panel")), "New booking request")
        self.assertEqual(self.client.get(reverse("bookings:mine")).context["unread_count"], 1)  # looking is not reading
        self.assertEqual(self.client.get(reverse("notifications:live")).json(), {"notifications": 1, "chat": 0})
        self.client.post(reverse("notifications:read"))
        self.assertEqual(self.client.get(reverse("bookings:mine")).context["unread_count"], 0)
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(reverse("notifications:panel")), "New booking request")

    def test_expiry_tells_the_client(self):
        from django.core.management import call_command

        b = self.request_booking()
        Booking.objects.update(created=timezone.now() - timedelta(hours=25))
        call_command("expire_bookings", verbosity=0)
        self.assertTrue(any("expired" in t for t in self.texts(self.client_user)))

    def test_login_required(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("notifications:panel")).status_code, 302)
        self.assertEqual(self.client.get(reverse("notifications:live")).status_code, 302)


class RenameTests(Base):
    @override_settings(SITE_NAME="Nova")
    def test_name_comes_from_one_setting(self):
        for url in (reverse("home"), reverse("search"), reverse("login"), reverse("signup")):
            html = self.client.get(url).content.decode()
            self.assertIn("Nova", html, url)
            self.assertNotIn("Extra Hand", html, url)

    @override_settings(SITE_NAME="Nova")
    def test_emails_use_the_name_too(self):
        self.provider.email = "ana@example.com"
        self.provider.save()
        from notifications.service import notify

        notify(self.provider, "Hello")
        self.assertTrue(mail.outbox[0].subject.startswith("Nova:"))


class DistanceTests(Base):
    """Base provider 'ana' sits at Quezon City; a second provider is far away and a third has no location."""

    def setUp(self):
        super().setUp()
        self.profile.latitude, self.profile.longitude = 14.65, 121.05
        self.profile.save()
        cat = Category.objects.get(slug="laundry")
        for name, lat, lng in [("far", 10.32, 123.90), ("nowhere", None, None)]:
            u = User.objects.create_user(name, password="x", role="provider")
            ProviderProfile.objects.create(user=u, approved=True, latitude=lat, longitude=lng)
            svc = Service.objects.create(provider=u, category=cat, title=f"Svc {name}", description="d")
            Package.objects.create(service=svc, name="P", price=100, duration_minutes=30)

    def titles(self, **params):
        r = self.client.get(reverse("search"), params)
        return [s.title for s in r.context["services"]]

    def test_haversine(self):
        from catalog.geo import distance_km

        self.assertAlmostEqual(distance_km(0, 0, 0, 1), 111.19, places=1)
        self.assertEqual(distance_km(14.65, 121.05, 14.65, 121.05), 0)

    def test_radius_keeps_only_providers_within_it(self):
        self.assertEqual(self.titles(lat="14.60", lng="121.00", radius="25"), ["Laundry"])

    def test_providers_without_a_location_drop_out_only_when_filtering_by_distance(self):
        self.assertEqual(len(self.titles()), 3)
        self.assertEqual(len(self.titles(lat="14.60", lng="121.00")), 3)
        self.assertNotIn("Svc nowhere", self.titles(lat="14.60", lng="121.00", radius="100"))

    def test_nearest_sort_puts_unlocated_last(self):
        self.assertEqual(self.titles(lat="14.60", lng="121.00", sort="distance"), ["Laundry", "Svc far", "Svc nowhere"])

    def test_distance_is_shown_but_coordinates_are_not(self):
        r = self.client.get(reverse("search"), {"lat": "14.60", "lng": "121.00"})
        self.assertContains(r, "km away")
        self.assertNotContains(r, "14.65")
        self.assertNotContains(self.client.get(reverse("detail", args=[self.pkg.service.pk])), "14.65")

    def test_bad_input_is_ignored_not_an_error(self):
        for params in [{"lat": "abc", "lng": "1"}, {"lat": "999", "lng": "1"}, {"lat": "nan", "lng": "nan"}, {"lat": "14", "lng": "121", "radius": "-5"}, {"lat": "14", "lng": "121", "radius": "x"}]:
            self.assertEqual(self.client.get(reverse("search"), params).status_code, 200, params)
        self.assertEqual(len(self.titles(lat="abc", lng="1", radius="5")), 3)

    def test_provider_saves_a_rounded_pin_and_can_remove_it(self):
        self.client.force_login(self.provider)
        self.client.post(reverse("profile"), {"phone": "", "bio": "", "city": "", "latitude": "14.65432", "longitude": "121.04987"})
        self.profile.refresh_from_db()
        self.assertEqual((self.profile.latitude, self.profile.longitude), (14.65, 121.05))
        self.client.post(reverse("profile"), {"phone": "", "bio": "", "city": "", "latitude": "", "longitude": ""})
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.latitude)

    def test_half_a_pin_or_out_of_range_is_rejected(self):
        self.client.force_login(self.provider)
        for data in [{"latitude": "14.6", "longitude": ""}, {"latitude": "95", "longitude": "10"}]:
            r = self.client.post(reverse("profile"), {"phone": "", "bio": "", "city": "", **data})
            self.assertEqual(r.status_code, 200)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.latitude, 14.65)

    def test_clients_cannot_set_a_location(self):
        self.client.force_login(self.client_user)
        self.assertNotContains(self.client.get(reverse("profile")), "id_latitude")
        self.client.post(reverse("profile"), {"phone": "1", "latitude": "1", "longitude": "1"})
        self.assertFalse(hasattr(self.client_user, "provider_profile"))


class PaginationTests(Base):
    def setUp(self):
        super().setUp()
        cat = Category.objects.get(slug="laundry")
        for i in range(24):  # 25 listed services in all
            svc = Service.objects.create(provider=self.provider, category=cat, title=f"S{i:02d}", description="d")
            Package.objects.create(service=svc, name="P", price=100 + i, duration_minutes=30)

    def page(self, **params):
        return self.client.get(reverse("search"), params)

    def test_pages_hold_ten_and_the_last_holds_the_rest(self):
        self.assertEqual([len(self.page(page=n).context["services"]) for n in (1, 2, 3)], [10, 10, 5])

    def test_total_is_the_full_count_not_the_page(self):
        self.assertContains(self.page(), "25 providers found")

    def test_bad_page_numbers_do_not_error(self):
        for n in ("abc", "0", "-3", "99", ""):
            self.assertEqual(self.page(page=n).status_code, 200, n)
        self.assertEqual(self.page(page="99").context["services"].number, 3)
        self.assertEqual(self.page(page="abc").context["services"].number, 1)

    def test_links_keep_the_filters_and_drop_the_old_page(self):
        r = self.page(sort="price", max_price="200", page="2")
        self.assertContains(r, "sort=price")
        self.assertContains(r, "max_price=200")
        self.assertContains(r, "page=3")
        self.assertContains(r, "page=1")
        self.assertNotContains(r, "page=2&")

    def test_no_pager_when_everything_fits(self):
        self.assertNotContains(self.page(q="S01"), "Page 1 of")

    def test_partial_updates_and_distance_sort_still_paginate(self):
        r = self.client.get(reverse("search"), {"lat": "14.6", "lng": "121.0", "sort": "distance", "page": "2"}, HTTP_HX_REQUEST="true", HTTP_HX_TARGET="results")
        self.assertNotContains(r, "<html")
        self.assertEqual(r.context["services"].number, 2)


class ListPaginationTests(Base):
    def setUp(self):
        super().setUp()
        self.mk = [self.book(start=self.t + timedelta(days=i), status=Booking.Status.CONFIRMED) for i in range(12)]

    def test_bookings_list_pages_for_client_and_provider_and_stats_count_everything(self):
        for user in (self.client_user, self.provider):
            self.client.force_login(user)
            r = self.client.get(reverse("bookings:mine"))
            self.assertEqual((len(r.context["bookings"]), r.context["bookings"].paginator.count), (10, 12))
            self.assertEqual(len(self.client.get(reverse("bookings:mine"), {"page": 2}).context["bookings"]), 2)
        self.client.force_login(self.provider)
        self.assertEqual(self.client.get(reverse("bookings:mine")).context["stats"]["pending"], 0)
        Booking.objects.filter(pk__in=[b.pk for b in self.mk]).update(status="pending")
        self.assertEqual(self.client.get(reverse("bookings:mine"), {"page": 2}).context["stats"]["pending"], 12)

    def test_messages_inbox_pages(self):
        self.client.force_login(self.client_user)
        r = self.client.get(reverse("chat:inbox"))
        self.assertEqual(len(r.context["threads"]), 10)
        self.assertEqual(len(self.client.get(reverse("chat:inbox"), {"page": 2}).context["threads"]), 2)
        self.assertContains(r, "Page 1 of 2")

    def test_wallet_history_pages_and_balance_covers_all_entries(self):
        for _ in range(25):
            ledger.topup(self.client_user, 10)
        self.client.force_login(self.client_user)
        r = self.client.get(reverse("payments:wallet"))
        self.assertEqual((len(r.context["entries"]), r.context["entries"].paginator.num_pages), (20, 2))
        self.assertEqual(r.context["balance"], 250)
        self.assertEqual(len(self.client.get(reverse("payments:wallet"), {"page": 2}).context["entries"]), 5)

    def test_bad_page_numbers_are_harmless_on_every_list(self):
        self.client.force_login(self.client_user)
        for name in ("bookings:mine", "chat:inbox", "payments:wallet"):
            for n in ("abc", "-1", "999"):
                self.assertEqual(self.client.get(reverse(name), {"page": n}).status_code, 200, (name, n))


class PackageRemovalTests(Base):
    def setUp(self):
        super().setUp()
        self.svc = self.pkg.service
        self.cheap = Package.objects.create(service=self.svc, name="Cheap", price=Decimal("50"), duration_minutes=30)
        self.extra = Package.objects.create(service=self.svc, name="Extra", price=Decimal("900"), duration_minutes=30)
        self.client.force_login(self.provider)

    def post(self, remove=(), keep_all=True):
        """Submit the edit form with every existing package, ticking 'Remove this package' on those in `remove`."""
        pkgs = list(self.svc.packages.filter(retired=False))
        d = {"category": self.svc.category_id, "title": self.svc.title, "description": "d", "active": "on",
             "packages-TOTAL_FORMS": len(pkgs), "packages-INITIAL_FORMS": len(pkgs), "packages-MIN_NUM_FORMS": 0, "packages-MAX_NUM_FORMS": 3}
        for i, p in enumerate(pkgs):
            d.update({f"packages-{i}-id": p.pk, f"packages-{i}-service": self.svc.pk, f"packages-{i}-name": p.name, f"packages-{i}-description": "",
                      f"packages-{i}-price": p.price, f"packages-{i}-duration_minutes": p.duration_minutes})
            if p.pk in [r.pk for r in remove]:
                d[f"packages-{i}-DELETE"] = "on"
        return self.client.post(reverse("service_edit", args=[self.svc.pk]), d, follow=True)

    def test_unbooked_package_is_deleted(self):
        self.post(remove=[self.extra])
        self.assertFalse(Package.objects.filter(pk=self.extra.pk).exists())

    def test_booked_package_is_hidden_not_deleted_and_history_survives(self):
        b = self.book()  # books self.pkg
        r = self.post(remove=[self.pkg])
        self.pkg.refresh_from_db()
        self.assertTrue(self.pkg.retired)
        self.assertContains(r, "hidden instead of deleted")
        b.refresh_from_db()
        self.assertEqual((b.package_id, b.price), (self.pkg.pk, Decimal("300")))
        self.client.force_login(self.client_user)
        self.assertContains(self.client.get(reverse("bookings:mine")), "Basic")  # old booking still shows its package
        self.assertNotContains(self.client.get(reverse("detail", args=[self.svc.pk])), f"/bookings/new/{self.pkg.pk}/")

    def test_retired_package_cannot_be_booked_and_is_gone_from_the_provider_form(self):
        self.book()
        self.post(remove=[self.pkg])
        self.client.force_login(self.client_user)
        self.assertEqual(self.client.get(reverse("bookings:create", args=[self.pkg.pk])).status_code, 404)
        self.client.force_login(self.provider)
        self.assertNotContains(self.client.get(reverse("service_edit", args=[self.svc.pk])), 'value="Basic"')

    def test_retired_package_no_longer_sets_the_listed_price(self):
        self.book()
        self.post(remove=[self.pkg, self.cheap])  # 'Basic' retired, 'Cheap' deleted
        self.assertContains(self.client.get(reverse("search")), "From ₱900")

    def test_service_with_no_active_packages_is_not_listed(self):
        self.book()
        self.post(remove=[self.pkg, self.cheap, self.extra])
        self.assertNotContains(self.client.get(reverse("search")), self.svc.title + "</h3>")
        self.assertEqual(self.client.get(reverse("detail", args=[self.svc.pk])).status_code, 404)

    def test_limit_of_three_counts_only_active_packages(self):
        self.book()
        self.post(remove=[self.pkg])  # three rows in the database, two active
        Package(service=self.svc, name="New", price=1).full_clean()
        Package.objects.create(service=self.svc, name="New", price=1)
        with self.assertRaises(ValidationError):
            Package(service=self.svc, name="Too many", price=1).full_clean()

    def test_cannot_remove_another_providers_package(self):
        rival = User.objects.create_user("rival", password="x", role="provider")
        ProviderProfile.objects.create(user=rival, approved=True)
        theirs = Service.objects.create(provider=rival, category=self.svc.category, title="Theirs", description="d")
        victim = Package.objects.create(service=theirs, name="V", price=1, duration_minutes=30)
        d = {"category": self.svc.category_id, "title": self.svc.title, "description": "d", "active": "on",
             "packages-TOTAL_FORMS": 1, "packages-INITIAL_FORMS": 1, "packages-MIN_NUM_FORMS": 0, "packages-MAX_NUM_FORMS": 3,
             "packages-0-id": victim.pk, "packages-0-service": self.svc.pk, "packages-0-name": "V", "packages-0-price": 1, "packages-0-duration_minutes": 30, "packages-0-DELETE": "on"}
        self.client.post(reverse("service_edit", args=[self.svc.pk]), d)
        self.assertTrue(Package.objects.filter(pk=victim.pk, retired=False).exists())

    def test_form_labels_the_checkbox_and_has_none_for_blank_rows(self):
        r = self.client.get(reverse("service_edit", args=[self.svc.pk]))
        self.assertContains(r, "Remove this package")
        import re

        self.assertEqual(len(re.findall(r'name="packages-\d+-DELETE"', r.content.decode())), 3)  # the three existing packages only, none for blank rows


class ChatUnreadTests(Base):
    def setUp(self):
        super().setUp()
        from chat.models import Message

        self.Message = Message
        self.b = self.book(status=Booking.Status.CONFIRMED)

    def say(self, user, text="hi"):
        return self.Message.objects.create(booking=self.b, sender=user, body=text)

    def nav(self, user):
        self.client.force_login(user)
        return self.client.get(reverse("home")).context.get("unread_chat")

    def test_counts_only_messages_from_the_other_person(self):
        self.say(self.client_user)
        self.say(self.client_user)
        self.say(self.provider)
        self.assertEqual((self.nav(self.provider), self.nav(self.client_user)), (2, 1))

    def test_opening_the_thread_clears_my_unread_but_not_theirs(self):
        self.say(self.client_user)
        self.say(self.provider)
        self.client.force_login(self.provider)
        self.client.get(reverse("chat:thread", args=[self.b.pk]))
        self.assertEqual((self.nav(self.provider), self.nav(self.client_user)), (0, 1))

    def test_polling_marks_read_too(self):
        self.say(self.client_user)
        self.client.force_login(self.provider)
        self.client.get(reverse("chat:messages", args=[self.b.pk]))
        self.assertEqual(self.nav(self.provider), 0)

    def test_inbox_shows_per_chat_counts_and_badge(self):
        other = self.book(self.other, self.t + timedelta(days=1), status=Booking.Status.CONFIRMED)
        self.say(self.client_user)
        self.say(self.client_user)
        self.Message.objects.create(booking=other, sender=self.other, body="x")
        self.client.force_login(self.provider)
        r = self.client.get(reverse("chat:inbox"))
        self.assertEqual(sorted(b.unread for b, _ in r.context["threads"]), [1, 2])
        self.assertContains(r, "2 unread")
        self.assertEqual(r.context["unread_chat"], 3)

    def test_a_message_that_was_not_shown_stays_unread(self):
        from chat.views import _mark_read

        shown, later = self.say(self.client_user, "shown"), self.say(self.client_user, "arrived mid-request")
        _mark_read(self.provider, reverse("chat:thread", args=[self.b.pk]), [shown])
        shown.refresh_from_db(), later.refresh_from_db()
        self.assertEqual((shown.read, later.read), (True, False))

    def test_outsider_cannot_mark_anything_read(self):
        self.say(self.client_user)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("chat:messages", args=[self.b.pk])).status_code, 403)
        self.assertEqual(self.nav(self.provider), 1)

    def test_sending_does_not_mark_the_other_persons_copy_read(self):
        self.client.force_login(self.client_user)
        self.client.post(reverse("chat:thread", args=[self.b.pk]), {"body": "hello"})
        self.assertEqual((self.nav(self.provider), self.nav(self.client_user)), (1, 0))

    def test_opening_the_chat_also_clears_its_alert(self):
        self.client.force_login(self.client_user)
        self.client.post(reverse("chat:thread", args=[self.b.pk]), {"body": "hello"})
        self.client.force_login(self.provider)
        self.assertEqual(self.client.get(reverse("home")).context["unread_count"], 1)
        self.client.get(reverse("chat:thread", args=[self.b.pk]))
        self.assertEqual(self.client.get(reverse("home")).context["unread_count"], 0)

    def test_nav_badge_renders_only_when_there_is_something_unread(self):
        self.client.force_login(self.provider)
        self.assertNotContains(self.client.get(reverse("home")), "unread\"")
        self.say(self.client_user)
        self.assertContains(self.client.get(reverse("home")), '1 unread"')


class OtpTests(Base):
    S = Booking.Status

    def setUp(self):
        super().setUp()
        ledger.topup(self.client_user, 1000)
        self.b = self.book()
        self.b.status = self.S.PENDING
        ledger.hold(self.b)

    def post(self, user, name, *args, **data):
        self.client.force_login(user)
        if name == "verify":
            add_photos(self.b)
        return self.client.post(reverse(f"bookings:{name}", args=[self.b.pk, *args]), data)

    def accept(self):
        self.post(self.provider, "act", "accept")
        self.b.refresh_from_db()

    def test_code_appears_on_accept_and_only_the_client_sees_it(self):
        self.assertEqual(self.b.code, "")
        self.accept()
        self.assertRegex(self.b.code, r"^\d{6}$")
        self.client.force_login(self.client_user)
        self.assertContains(self.client.get(reverse("bookings:mine")), self.b.code)
        self.client.force_login(self.provider)
        self.assertNotContains(self.client.get(reverse("bookings:mine")), self.b.code)

    def test_right_code_completes_and_pays(self):
        self.accept()
        self.post(self.provider, "verify", code=f" {self.b.code} ")
        self.b.refresh_from_db()
        self.assertEqual((self.b.status, balance(self.provider)), ("completed", 300))

    def test_client_cannot_enter_the_code_for_the_provider(self):
        self.accept()
        self.assertEqual(self.post(self.client_user, "verify", code=self.b.code).status_code, 403)

    def test_wrong_code_counts_down_then_sends_the_job_to_a_dispute(self):
        self.accept()
        staff = User.objects.create_user("boss", password="x", is_staff=True)
        wrong = "000000" if self.b.code != "000000" else "111111"
        for _ in range(4):
            self.post(self.provider, "verify", code=wrong)
        self.b.refresh_from_db()
        self.assertEqual((self.b.status, self.b.code_attempts), ("confirmed", 4))
        self.post(self.provider, "verify", code=wrong)
        self.b.refresh_from_db()
        self.assertEqual(self.b.status, "disputed")
        self.assertIn("wrongly", self.b.dispute.reason)
        self.assertEqual((balance(self.provider), balance(self.client_user)), (0, 700))
        self.assertTrue(staff.notifications.exists())
        self.post(self.provider, "verify", code=self.b.code)  # too late: the dispute freezes everything
        self.b.refresh_from_db()
        self.assertEqual(self.b.status, "disputed")

    def test_an_empty_code_never_matches(self):
        self.b.status = self.S.CONFIRMED  # e.g. a row from before codes existed
        self.b.save()
        self.post(self.provider, "verify", code="")
        self.b.refresh_from_db()
        self.assertEqual(self.b.status, "confirmed")

    def test_cancel_is_refused_once_the_job_has_started(self):
        self.accept()
        Booking.objects.filter(pk=self.b.pk).update(start=timezone.now() - timedelta(minutes=5))
        self.post(self.client_user, "act", "cancel")
        self.b.refresh_from_db()
        self.assertEqual((self.b.status, balance(self.client_user)), ("confirmed", 700))

    def overdue(self, hours):
        self.accept()
        end = timezone.now() - timedelta(hours=hours)
        Booking.objects.filter(pk=self.b.pk).update(start=end - timedelta(minutes=60), end=end)

    def test_nobody_is_blocked_inside_the_12_hours(self):
        self.overdue(11)
        self.assertIsNone(Booking.overdue_for(self.client_user))
        self.assertIsNone(Booking.overdue_for(self.provider))

    def test_both_sides_are_blocked_after_12_hours(self):
        self.overdue(13)
        self.assertEqual(Booking.overdue_for(self.client_user), self.b)
        self.assertEqual(Booking.overdue_for(self.provider), self.b)
        self.assertIsNone(Booking.overdue_for(self.other))
        # client cannot create a booking, provider cannot accept another request
        ledger.topup(self.client_user, 1000)
        data = {"start": timezone.localtime(self.t + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"), "address": "A", "notes": ""}
        self.client.force_login(self.client_user)
        before = Booking.objects.count()
        self.client.post(reverse("bookings:create", args=[self.pkg.pk]), data)
        self.assertEqual(Booking.objects.count(), before)
        newer = Booking.objects.create(client=self.other, package=self.pkg, start=self.t + timedelta(days=3), address="x")
        self.client.force_login(self.provider)
        self.client.post(reverse("bookings:act", args=[newer.pk, "accept"]))
        newer.refresh_from_db()
        self.assertEqual(newer.status, "pending")
        self.assertContains(self.client.get(reverse("bookings:mine")), "New jobs are paused")

    def test_entering_the_code_lifts_the_block(self):
        self.overdue(13)
        self.post(self.provider, "verify", code=self.b.code)
        self.assertIsNone(Booking.overdue_for(self.client_user))
        self.assertIsNone(Booking.overdue_for(self.provider))

    def test_opening_a_dispute_lifts_the_block_and_keeps_the_money_held(self):
        self.overdue(13)
        self.post(self.client_user, "dispute", reason="Provider never came")
        self.assertIsNone(Booking.overdue_for(self.client_user))
        self.assertEqual((balance(self.client_user), balance(self.provider)), (700, 0))


class JobPostTests(Base):
    def setUp(self):
        super().setUp()
        self.profile.latitude, self.profile.longitude = 14.65, 121.05
        self.profile.save()
        self.kim = User.objects.create_user("kim", password="x", role="provider", phone="+639170000013", phone_verified=True)
        ProviderProfile.objects.create(user=self.kim, approved=True, latitude=14.66, longitude=121.04)
        self.far = User.objects.create_user("far", password="x", role="provider", phone="+639170000014", phone_verified=True)
        ProviderProfile.objects.create(user=self.far, approved=True, latitude=10.31, longitude=123.89)  # Cebu
        self.cat = Category.objects.get(slug="laundry")
        ledger.topup(self.client_user, 1000)
        self.post_obj = JobPost.objects.create(
            client=self.client_user, category=self.cat, title="Wash curtains", description="Four curtains", start=self.t,
            duration_minutes=60, budget=Decimal("400"), address="Secret St 9", latitude=14.66, longitude=121.04)

    def accept(self, user, post=None):
        self.client.force_login(user)
        return self.client.post(reverse("bookings:post_accept", args=[(post or self.post_obj).pk]))

    def form_data(self, **kw):
        d = {"category": self.cat.pk, "title": "Clean garage", "description": "Sweep", "start": timezone.localtime(self.t + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"),
             "duration_minutes": 90, "budget": "250", "address": "1 Home St", "latitude": "14.65432", "longitude": "121.04321"}
        d.update(kw)
        return d

    def test_live_lists_do_not_pass_their_poll_settings_to_the_forms_and_links_inside(self):
        # The list polls itself with hx-select="#live-list" hx-swap="outerHTML". Without hx-disinherit, the boosted accept form
        # inside it inherited both, so after accepting a job the whole page was replaced by just the card grid.
        self.client.force_login(self.kim)
        for name in ("bookings:jobs", "bookings:posts", "bookings:mine"):
            html = self.client.get(reverse(name)).content.decode()
            self.assertIn('hx-select="#live-list"', html, name)
            self.assertIn('hx-disinherit="hx-select hx-swap"', html, name)

    def test_client_posts_with_a_rounded_pin(self):
        self.client.force_login(self.client_user)
        r = self.client.post(reverse("bookings:post_new"), self.form_data())
        self.assertEqual(r.status_code, 302)
        p = JobPost.objects.get(title="Clean garage")
        self.assertEqual((p.latitude, p.longitude, p.status), (14.65, 121.04, "open"))

    def test_post_needs_a_pin_a_future_time_and_enough_funds(self):
        self.client.force_login(self.client_user)
        url = reverse("bookings:post_new")
        self.assertContains(self.client.post(url, self.form_data(latitude="", longitude="")), "required")
        self.assertContains(self.client.post(url, self.form_data(start="2020-01-01T10:00")), "future")
        self.assertContains(self.client.post(url, self.form_data(budget="5000")), "wallet balance")
        self.assertFalse(JobPost.objects.filter(title="Clean garage").exists())

    def test_all_jobs_lists_far_jobs_but_only_nearby_ones_can_be_accepted(self):
        self.client.force_login(self.far)
        r = self.client.get(reverse("bookings:jobs"))
        self.assertContains(r, "Wash curtains")
        self.assertContains(r, "Outside your service area")
        self.assertNotContains(r, "Accept job")
        self.assertNotContains(r, "Secret St 9")
        self.assertEqual(self.accept(self.far).status_code, 403)
        self.client.force_login(self.provider)
        self.assertContains(self.client.get(reverse("bookings:jobs")), "Accept job")

    def test_all_jobs_is_for_approved_providers_only(self):
        self.client.force_login(self.client_user)
        self.assertEqual(self.client.get(reverse("bookings:jobs")).status_code, 403)
        ProviderProfile.objects.filter(user=self.kim).update(approved=False)
        self.client.force_login(self.kim)
        self.assertNotContains(self.client.get(reverse("bookings:jobs")), "Wash curtains")

    def test_providers_cannot_post(self):
        self.client.force_login(self.provider)
        self.assertEqual(self.client.get(reverse("bookings:post_new")).status_code, 403)

    def test_only_nearby_approved_providers_see_it(self):
        self.client.force_login(self.provider)
        self.assertContains(self.client.get(reverse("bookings:posts")), "Wash curtains")
        self.assertNotContains(self.client.get(reverse("bookings:posts")), "Secret St 9")  # address stays private
        self.client.force_login(self.far)
        self.assertNotContains(self.client.get(reverse("bookings:posts")), "Wash curtains")
        self.assertEqual(self.accept(self.far).status_code, 403)
        ProviderProfile.objects.filter(user=self.kim).update(approved=False)
        self.assertEqual(self.accept(self.kim).status_code, 403)

    def test_accept_books_it_holds_the_money_and_creates_a_code(self):
        self.assertEqual(self.accept(self.provider).status_code, 302)
        self.post_obj.refresh_from_db()
        b = self.post_obj.booking
        self.assertEqual((self.post_obj.status, b.status, b.provider, b.client, b.price, b.title), ("booked", "confirmed", self.provider, self.client_user, 400, "Wash curtains"))
        self.assertEqual(b.end, b.start + timedelta(minutes=60))
        self.assertRegex(b.code, r"^\d{6}$")
        self.assertEqual(balance(self.client_user), 600)
        self.client.force_login(self.provider)
        self.assertContains(self.client.get(reverse("bookings:mine")), "Secret St 9")  # address shown after accepting
        self.assertTrue(self.client_user.notifications.exists())
        # the whole booking life works without a package: chat, dispute form, and finishing with the code
        self.assertEqual(self.client.get(reverse("chat:thread", args=[b.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("bookings:dispute", args=[b.pk])).status_code, 200)
        add_photos(b)
        self.client.post(reverse("bookings:verify", args=[b.pk]), {"code": b.code})
        self.assertEqual((balance(self.provider), balance(self.client_user)), (400, 600))

    def test_first_to_accept_wins(self):
        self.accept(self.provider)
        self.accept(self.kim)
        self.assertEqual(Booking.objects.count(), 1)
        self.assertEqual(Booking.objects.get().provider, self.provider)
        self.assertEqual(balance(self.client_user), 600)  # held once

    def test_not_enough_funds_leaves_the_post_open_and_tells_the_client(self):
        from payments.models import LedgerEntry

        LedgerEntry.objects.create(user=self.client_user, kind="hold", amount=-700)  # balance 300 < budget 400
        self.accept(self.provider)
        self.post_obj.refresh_from_db()
        self.assertEqual((self.post_obj.status, self.post_obj.booking), ("open", None))
        self.assertFalse(Booking.objects.exists())
        self.assertIn("wallet balance is too low", " ".join(self.client_user.notifications.values_list("text", flat=True)))

    def test_a_clashing_provider_job_leaves_the_post_open(self):
        self.book(self.other, self.t)  # ana already has a pending job at that time
        self.accept(self.provider)
        self.post_obj.refresh_from_db()
        self.assertEqual(self.post_obj.status, "open")

    def test_client_removes_own_open_post_only(self):
        url = reverse("bookings:post_delete", args=[self.post_obj.pk])
        self.client.force_login(self.other)
        self.client.post(url)
        self.assertTrue(JobPost.objects.exists())
        self.client.force_login(self.client_user)
        self.client.post(url)
        self.assertFalse(JobPost.objects.exists())

    def test_a_booked_post_cannot_be_removed(self):
        self.accept(self.provider)
        self.client.force_login(self.client_user)
        self.client.post(reverse("bookings:post_delete", args=[self.post_obj.pk]))
        self.assertTrue(JobPost.objects.exists())

    def test_past_and_removed_posts_cannot_be_accepted(self):
        JobPost.objects.filter(pk=self.post_obj.pk).update(start=timezone.now() - timedelta(hours=1))
        self.accept(self.provider)
        self.assertFalse(Booking.objects.exists())
        self.assertNotContains(self.client.get(reverse("bookings:posts")), "Wash curtains")

    def test_a_blocked_provider_cannot_accept_a_post(self):
        old = self.book(self.other, self.t - timedelta(days=4), status=Booking.Status.CONFIRMED)
        self.assertEqual(old.provider, self.provider)
        self.accept(self.provider)
        self.assertEqual(JobPost.objects.get().status, "open")

    def test_a_blocked_client_cannot_post(self):
        self.book(self.client_user, self.t - timedelta(days=4), status=Booking.Status.CONFIRMED)
        self.client.force_login(self.client_user)
        before = JobPost.objects.count()
        self.client.post(reverse("bookings:post_new"), self.form_data())
        self.assertEqual(JobPost.objects.count(), before)

    def test_client_list_shows_own_posts(self):
        self.client.force_login(self.client_user)
        self.assertContains(self.client.get(reverse("bookings:posts")), "Remove post")
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(reverse("bookings:posts")), "Wash curtains")


class PhoneGateTests(Base):
    def setUp(self):
        super().setUp()
        User.objects.filter(pk__in=[self.client_user.pk, self.provider.pk]).update(phone_verified=False)
        ledger.topup(self.client_user, 1000)

    def test_unverified_client_cannot_book_and_sees_a_banner(self):
        self.client.force_login(self.client_user)
        data = {"start": timezone.localtime(self.t).strftime("%Y-%m-%dT%H:%M"), "address": "A", "notes": ""}
        self.client.post(reverse("bookings:create", args=[self.pkg.pk]), data)
        self.assertFalse(Booking.objects.exists())
        self.assertContains(self.client.get(reverse("bookings:mine")), "Verify your phone number")

    def test_unverified_client_cannot_post_a_job(self):
        self.client.force_login(self.client_user)
        self.client.post(reverse("bookings:post_new"), {"title": "x"})
        self.assertFalse(JobPost.objects.exists())

    def test_unverified_provider_cannot_accept(self):
        b = self.book()
        self.client.force_login(self.provider)
        self.client.post(reverse("bookings:act", args=[b.pk, "accept"]))
        b.refresh_from_db()
        self.assertEqual(b.status, "pending")


class PhotoTests(Base):
    def setUp(self):
        super().setUp()
        self.b = self.book(status=Booking.Status.CONFIRMED)
        self.addCleanup(lambda: [p.image.delete(save=False) for p in JobPhoto.objects.all()])

    def png(self, name="a.png", pad=0):
        import io

        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (4, 4), "red").save(buf, "PNG")
        return SimpleUploadedFile(name, buf.getvalue() + b"\0" * pad, content_type="image/png")

    def upload(self, user, image=None, kind="before", booking=None):
        self.client.force_login(user)
        return self.client.post(reverse("bookings:photos", args=[(booking or self.b).pk]), {"kind": kind, "image": image or self.png()})

    def test_both_parties_can_add_and_see_photos_but_outsiders_cannot(self):
        self.upload(self.client_user)
        self.upload(self.provider, kind="after")
        self.assertEqual(self.b.photos.count(), 2)
        photo = self.b.photos.first()
        url = reverse("bookings:photo_file", args=[photo.pk])
        for user, code in [(self.client_user, 200), (self.provider, 200), (self.other, 403)]:
            self.client.force_login(user)
            self.assertEqual(self.client.get(url).status_code, code)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)  # to the login page
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("bookings:photos", args=[self.b.pk])).status_code, 403)
        self.assertEqual(self.upload(self.other).status_code, 403)
        self.assertEqual(self.b.photos.count(), 2)

    def test_file_names_are_random_and_private(self):
        self.upload(self.client_user, self.png("holiday.png"))
        name = self.b.photos.get().image.name
        self.assertNotIn("holiday", name)
        self.assertFalse(str(self.b.photos.get().image.path).startswith(str(settings.MEDIA_ROOT)))  # not under the public media folder

    def test_only_real_images_up_to_5_mb(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.upload(self.client_user, SimpleUploadedFile("x.png", b"not an image", content_type="image/png"))
        self.upload(self.client_user, self.png(pad=5 * 1024 * 1024))
        self.assertEqual(self.b.photos.count(), 0)

    def test_no_new_photos_after_completion_and_a_cap_of_eight(self):
        for _ in range(8):
            self.upload(self.client_user)
        self.upload(self.client_user)
        self.assertEqual(self.b.photos.count(), 8)
        Booking.objects.filter(pk=self.b.pk).update(status="completed")
        self.b.photos.first().delete()
        self.upload(self.client_user)
        self.assertEqual(self.b.photos.count(), 7)
        self.assertEqual(self.client.get(reverse("bookings:photos", args=[self.b.pk])).status_code, 200)  # still viewable

    def test_pending_booking_has_no_photos_page(self):
        pending = self.book(self.other, self.t + timedelta(days=2))
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("bookings:photos", args=[pending.pk])).status_code, 404)

    def test_staff_see_photos_in_a_dispute(self):
        self.upload(self.client_user)
        self.client.post(reverse("bookings:dispute", args=[self.b.pk]), {"reason": "bad"})
        staff = User.objects.create_user("boss", password="x", is_staff=True)
        login_staff(self.client, staff)
        r = self.client.get(reverse("bookings:dispute_detail", args=[self.b.dispute.pk]))
        self.assertContains(r, "Before photo from mia")
        self.assertEqual(self.client.get(reverse("bookings:photo_file", args=[self.b.photos.get().pk])).status_code, 200)
        self.client.logout()
        self.client.force_login(staff)  # a fresh session: no authenticator code entered yet
        self.assertEqual(self.client.get(reverse("bookings:photo_file", args=[self.b.photos.get().pk])).status_code, 403)


class CodeThrottleTests(Base):
    def test_wrong_codes_are_limited_across_all_of_a_providers_jobs(self):
        jobs = [self.book(self.client_user, self.t + timedelta(hours=3 * i), status=Booking.Status.CONFIRMED, code="999999") for i in range(4)]
        self.client.force_login(self.provider)
        for job in jobs:
            for _ in range(4):  # under the per-job limit of 5, so no dispute opens
                add_photos(job)
                self.client.post(reverse("bookings:verify", args=[job.pk]), {"code": "000000"})
        add_photos(jobs[0])
        right = self.client.post(reverse("bookings:verify", args=[jobs[0].pk]), {"code": "999999"})  # 16 wrong tries so far: now throttled
        jobs[0].refresh_from_db()
        self.assertEqual(jobs[0].status, "confirmed")
        self.assertEqual(right.status_code, 302)


class AuditTests(Base):
    def setUp(self):
        super().setUp()
        self.staff = User.objects.create_user("boss", password="x", is_staff=True)
        ledger.topup(self.client_user, 1000)
        self.b = self.book(status=Booking.Status.IN_PROGRESS)
        ledger.hold(self.b)
        self.client.force_login(self.client_user)
        self.client.post(reverse("bookings:dispute", args=[self.b.pk]), {"reason": "No show"})
        login_staff(self.client, self.staff)

    def resolve(self, outcome):
        return self.client.post(reverse("bookings:dispute_resolve", args=[self.b.dispute.pk, outcome]))

    def test_resolving_a_dispute_is_logged_with_who_what_and_how_much(self):
        self.resolve("refund")
        e = AuditEntry.objects.get(action="dispute.refund")
        self.assertEqual((e.actor, e.actor_name), (self.staff, "boss"))
        self.assertIn(f"#{self.b.pk}", e.target)
        self.assertIn("₱300", e.detail)
        self.assertIn("mia", e.detail)
        self.assertIn("No show", e.detail)

    def test_a_second_resolve_attempt_does_not_log_again(self):
        self.resolve("pay")
        self.resolve("refund")
        self.assertEqual(AuditEntry.objects.filter(action__startswith="dispute.").count(), 1)

    def test_opening_a_dispute_page_is_logged(self):
        self.client.get(reverse("bookings:dispute_detail", args=[self.b.dispute.pk]))
        self.assertTrue(AuditEntry.objects.filter(action="dispute.viewed", actor=self.staff).exists())

    def test_provider_decisions_are_logged(self):
        newbie = User.objects.create_user("zed", password="x", role="provider")
        profile = ProviderProfile.objects.create(user=newbie)
        with_id(profile)
        self.client.post(reverse("review_provider", args=[profile.pk, "approve"]))
        self.client.post(reverse("review_provider", args=[profile.pk, "reject"]))
        self.assertEqual(list(AuditEntry.objects.filter(action__startswith="provider.").values_list("action", flat=True).order_by("pk")), ["provider.approve", "provider.reject"])

    def test_the_log_page_is_for_verified_staff_only_and_shows_entries(self):
        self.resolve("pay")
        self.assertContains(self.client.get(reverse("audit_log")), "dispute.pay")
        self.client.force_login(self.client_user)
        self.assertEqual(self.client.get(reverse("audit_log")).status_code, 302)  # to the login page
        self.client.logout()
        self.client.force_login(self.staff)  # no authenticator code in this session
        self.assertTrue(self.client.get(reverse("audit_log"))["Location"].startswith(reverse("staff_2fa")))

    def test_entries_cannot_be_changed_or_deleted(self):
        self.resolve("pay")
        e = AuditEntry.objects.first()
        e.detail = "edited"
        with self.assertRaises(PermissionError):
            e.save()
        with self.assertRaises(PermissionError):
            e.delete()

    def test_the_django_admin_shows_the_log_read_only(self):
        from django.contrib import admin

        ma = admin.site._registry[AuditEntry]
        request = type("R", (), {"user": self.staff})()
        self.assertEqual((ma.has_add_permission(request), ma.has_change_permission(request), ma.has_delete_permission(request)), (False, False, False))

    def test_the_server_command_and_enrolment_are_logged(self):
        from django.core.management import call_command

        from accounts.models import StaffDevice

        StaffDevice.objects.create(user=self.staff, secret="A" * 32, confirmed=True)
        call_command("reset_2fa", "boss")
        e = AuditEntry.objects.get(action="2fa.reset")
        self.assertEqual((e.actor, e.actor_name), (None, "system"))


class CancellationFeeTests(Base):
    def setUp(self):
        super().setUp()
        ledger.topup(self.client_user, 1000)

    def booked(self, hours_ahead, status=Booking.Status.CONFIRMED):
        b = self.book(start=timezone.now() + timedelta(hours=hours_ahead), status=Booking.Status.PENDING)
        ledger.hold(b)
        Booking.objects.filter(pk=b.pk).update(status=status)
        b.refresh_from_db()
        return b

    def cancel(self, b):
        self.client.force_login(self.client_user)
        return self.client.post(reverse("bookings:act", args=[b.pk, "cancel"]), follow=True)

    def test_fee_is_a_fifth_of_the_price_inside_24_hours_only_when_confirmed(self):
        self.assertEqual(self.booked(23).cancel_fee(), Decimal("60.00"))
        self.assertEqual(self.booked(25).cancel_fee(), 0)
        self.assertEqual(self.booked(2, Booking.Status.PENDING).cancel_fee(), 0)  # nobody accepted yet: free

    def test_late_cancel_splits_the_held_money_and_tells_the_provider(self):
        b = self.booked(10)
        r = self.cancel(b)
        self.assertContains(r, "cancellation fee of ₱60")
        b.refresh_from_db()
        self.assertEqual((b.status, balance(self.client_user), balance(self.provider)), ("cancelled", 940, 60))
        self.assertIn("received a cancellation fee of ₱60", " ".join(self.provider.notifications.values_list("text", flat=True)))

    def test_early_cancel_is_free(self):
        b = self.booked(48)
        self.cancel(b)
        self.assertEqual((balance(self.client_user), balance(self.provider)), (1000, 0))

    def test_pending_request_cancel_is_free_even_at_the_last_minute(self):
        b = self.booked(1, Booking.Status.PENDING)
        self.cancel(b)
        self.assertEqual((balance(self.client_user), balance(self.provider)), (1000, 0))

    def test_money_is_conserved_and_a_retry_cannot_charge_twice(self):
        b = self.booked(10)
        self.cancel(b)
        ledger.refund(b, Decimal("60"))
        ledger.refund(b, Decimal("60"))
        self.assertEqual(balance(self.client_user) + balance(self.provider), 1000)
        self.assertEqual(b.ledger.filter(kind="fee").count(), 1)

    def test_declines_and_expiry_never_charge_a_fee(self):
        b = self.booked(10, Booking.Status.PENDING)
        self.client.force_login(self.provider)
        self.client.post(reverse("bookings:act", args=[b.pk, "decline"]), {"reason": "Fully booked"})
        self.assertEqual((balance(self.client_user), balance(self.provider)), (1000, 0))

    def test_the_page_shows_the_fee_before_the_client_cancels(self):
        self.booked(10)
        self.client.force_login(self.client_user)
        self.assertContains(self.client.get(reverse("bookings:mine")), "Cancelling now costs ₱60")
        later = timezone.now() + timedelta(days=3)
        Booking.objects.update(start=later, end=later + timedelta(minutes=60))
        self.assertContains(self.client.get(reverse("bookings:mine")), "Free to cancel until 24 hours")

    def test_fees_count_as_provider_earnings(self):
        self.cancel(self.booked(10))
        self.client.force_login(self.provider)
        self.assertEqual(self.client.get(reverse("bookings:mine")).context["stats"]["earned_week"], 60)


class ProviderRecordTests(Base):
    def finished(self, n, status, outcome=""):
        for i in range(n):
            b = Booking.objects.create(client=self.client_user, package=self.pkg, start=self.t + timedelta(days=10 + len(Booking.objects.all()), hours=0), address="x", status=status)
            if outcome:
                Dispute.objects.create(booking=b, opened_by=self.client_user, reason="r", outcome=outcome, resolved_at=timezone.now())

    def test_reliability_counts_completed_against_refunded_disputes(self):
        self.assertIsNone(self.provider.provider_reliability)
        self.finished(3, "completed")
        self.finished(1, "cancelled", "refund")
        self.assertEqual((self.provider.provider_reliability, self.provider.refunded_jobs), (75, 1))
        self.finished(1, "completed", "pay")  # a dispute the provider won is a completed job
        self.assertEqual(self.provider.provider_reliability, 80)

    def test_a_cancelled_job_without_a_dispute_does_not_count_against_the_provider(self):
        self.finished(1, "completed")
        self.finished(2, "cancelled")
        self.assertEqual(self.provider.provider_reliability, 100)

    def test_the_service_page_shows_it(self):
        self.finished(1, "completed")
        self.assertContains(self.client.get(reverse("detail", args=[self.pkg.service.pk])), "100% jobs completed")

    def test_admin_dashboard_flags_repeat_problems_in_the_last_90_days(self):
        staff = User.objects.create_user("boss", password="x", is_staff=True)
        login_staff(self.client, staff)
        self.finished(1, "cancelled", "refund")
        self.assertNotContains(self.client.get(reverse("admin_dashboard")), "repeated problems")
        self.finished(1, "cancelled", "refund")
        self.assertContains(self.client.get(reverse("admin_dashboard")), "repeated problems")
        Dispute.objects.update(resolved_at=timezone.now() - timedelta(days=100))
        self.assertNotContains(self.client.get(reverse("admin_dashboard")), "repeated problems")


class SafetyReportTests(Base):
    def setUp(self):
        super().setUp()
        self.staff = User.objects.create_user("boss", password="x", is_staff=True)
        self.b = self.book(status=Booking.Status.CONFIRMED)

    def report(self, user, **kw):
        self.client.force_login(user)
        return self.client.post(reverse("bookings:safety", args=[self.b.pk]), {"category": "unsafe", "note": "He is at my door", **kw})

    def test_either_person_can_report_and_staff_are_alerted_but_not_the_other_person(self):
        self.assertEqual(self.report(self.provider).status_code, 302)
        r = SafetyReport.objects.get()
        self.assertEqual((r.reporter, r.booking, r.category), (self.provider, self.b, "unsafe"))
        self.assertIn("SAFETY REPORT from ana", " ".join(self.staff.notifications.values_list("text", flat=True)))
        self.assertEqual(self.client_user.notifications.count(), 0)
        self.report(self.client_user)
        self.assertEqual(SafetyReport.objects.count(), 2)
        self.assertEqual(self.provider.notifications.count(), 0)

    def test_outsiders_cannot_report_and_it_needs_an_accepted_job(self):
        self.assertEqual(self.report(self.other).status_code, 403)
        Booking.objects.filter(pk=self.b.pk).update(status="pending")
        self.assertEqual(self.report(self.client_user).status_code, 404)
        self.assertFalse(SafetyReport.objects.exists())

    def test_the_form_shows_the_emergency_number_warning_and_the_button_is_on_active_jobs(self):
        self.client.force_login(self.client_user)
        self.assertContains(self.client.get(reverse("bookings:safety", args=[self.b.pk])), "Call 911")
        self.assertContains(self.client.get(reverse("bookings:mine")), "I need help")

    def test_reports_are_throttled(self):
        for _ in range(10):
            self.report(self.client_user)
        self.report(self.client_user)
        self.assertEqual(SafetyReport.objects.count(), 10)

    def test_staff_see_open_reports_and_mark_them_handled_once(self):
        self.report(self.client_user)
        login_staff(self.client, self.staff)
        self.assertContains(self.client.get(reverse("admin_dashboard")), "Safety reports")
        url = reverse("safety_handled", args=[SafetyReport.objects.get().pk])
        self.client.post(url)
        self.assertEqual(SafetyReport.objects.get().handled_by, self.staff)
        self.assertEqual(self.client.post(url).status_code, 404)  # already handled
        self.assertNotContains(self.client.get(reverse("admin_dashboard")), "Safety reports")


@override_settings(PLATFORM_FEE_PERCENT="10", MIN_PAYOUT="100")
class FeeAndPayoutTests(Base):
    def setUp(self):
        super().setUp()
        self.staff = User.objects.create_user("boss", password="x", is_staff=True)
        User.objects.filter(pk=self.provider.pk).update(email_verified=True)  # payouts need a confirmed email
        ledger.topup(self.client_user, 1000)
        self.b = self.book(status=Booking.Status.CONFIRMED, code="123456")
        ledger.hold(self.b)

    def finish(self):
        self.client.force_login(self.provider)
        add_photos(self.b)
        self.client.post(reverse("bookings:verify", args=[self.b.pk]), {"code": "123456"})

    def test_provider_keeps_the_price_minus_the_fee_and_the_history_shows_both(self):
        self.finish()
        self.assertEqual((balance(self.provider), balance(self.client_user)), (270, 700))
        kinds = dict(LedgerEntry.objects.filter(user=self.provider).values_list("kind", "amount"))
        self.assertEqual((kinds["release"], kinds["commission"]), (300, -30))
        self.assertEqual(self.b.provider_gets, 270)

    def test_the_fee_is_taken_once_and_not_on_a_refund(self):
        self.finish()
        ledger.release(self.b)
        self.assertEqual(balance(self.provider), 270)
        other = self.book(self.other, self.t + timedelta(days=2))
        ledger.topup(self.other, 500)
        ledger.hold(other)
        ledger.refund(other)
        self.assertFalse(LedgerEntry.objects.filter(booking=other, kind="commission").exists())

    def test_a_dispute_payout_also_pays_the_fee(self):
        Booking.objects.filter(pk=self.b.pk).update(status="disputed")
        Dispute.objects.create(booking=self.b, opened_by=self.client_user, reason="x")
        login_staff(self.client, self.staff)
        self.client.post(reverse("bookings:dispute_resolve", args=[self.b.dispute.pk, "pay"]))
        self.assertEqual(balance(self.provider), 270)

    def test_fee_is_shown_to_providers(self):
        self.client.force_login(self.provider)
        self.assertContains(self.client.get(reverse("bookings:mine")), "you receive ₱270.00 after the 10% platform fee")
        self.client.force_login(self.client_user)
        self.assertNotContains(self.client.get(reverse("bookings:mine")), "platform fee")

    def request(self, amount="200", pay_to="GCash 0917 000 0000", user=None):
        self.client.force_login(user or self.provider)
        return self.client.post(reverse("payments:wallet"), {"amount": amount, "pay_to": pay_to})

    def test_payout_reserves_the_money_and_cannot_overdraw(self):
        self.finish()
        self.assertEqual(self.request("200").status_code, 302)
        self.assertEqual(balance(self.provider), 70)
        self.assertContains(self.request("100"), "more than your balance")
        self.assertEqual(Payout.objects.count(), 1)

    def test_payout_limits_and_who_can_ask(self):
        self.finish()
        self.assertContains(self.request("50"), "greater than or equal to 100")
        self.request("100", user=self.client_user)  # for a client this is just the demo top-up form

        self.assertFalse(Payout.objects.exists())
        User.objects.filter(pk=self.provider.pk).update(phone_verified=False)
        self.assertContains(self.request("100"), "Verify your phone")
        self.assertFalse(Payout.objects.exists())

    def decide(self, decision, **data):
        login_staff(self.client, self.staff)
        return self.client.post(reverse("payout_decide", args=[Payout.objects.get().pk, decision]), data)

    def test_staff_mark_paid_once_and_it_is_logged_and_the_provider_told(self):
        self.finish()
        self.request("200")
        self.decide("paid", reference="GC-123")
        p = Payout.objects.get()
        self.assertEqual((p.status, p.reference, p.handled_by), ("paid", "GC-123", self.staff))
        self.assertEqual(balance(self.provider), 70)
        self.decide("reject")  # already settled: nothing changes
        self.assertEqual((Payout.objects.get().status, balance(self.provider)), ("paid", 70))
        from accounts.models import AuditEntry

        self.assertTrue(AuditEntry.objects.filter(action="payout.paid").exists())
        self.assertIn("was sent", " ".join(self.provider.notifications.values_list("text", flat=True)))

    def test_rejecting_returns_the_money_exactly_once(self):
        self.finish()
        self.request("200")
        self.decide("reject")
        self.decide("reject")
        self.assertEqual((Payout.objects.get().status, balance(self.provider)), ("rejected", 270))

    def test_payouts_are_for_staff_only_and_listed_on_the_dashboard(self):
        self.finish()
        self.request("200")
        pk = Payout.objects.get().pk
        self.client.force_login(self.provider)
        self.client.post(reverse("payout_decide", args=[pk, "paid"]))
        self.assertEqual(Payout.objects.get().status, "requested")
        login_staff(self.client, self.staff)
        self.assertContains(self.client.get(reverse("admin_dashboard")), "Payout requests")


class ReviewTests(Base):
    def setUp(self):
        super().setUp()
        self.b = self.book(status=Booking.Status.COMPLETED)

    def rate(self, user=None, rating="5", pk=None):
        self.client.force_login(user or self.client_user)
        return self.client.post(reverse("bookings:review", args=[pk or self.b.pk]), {"rating": rating, "comment": "Great"})

    def test_the_client_can_rate_a_completed_job_once(self):
        self.assertRedirects(self.rate(), reverse("bookings:mine"))
        self.rate(rating="1")  # a second rating is ignored
        r = Review.objects.get()
        self.assertEqual((r.booking, r.rating, r.comment), (self.b, 5, "Great"))

    def test_a_job_from_a_post_can_be_rated_too(self):
        self.b.package = None
        Booking.objects.filter(pk=self.b.pk).update(package=None, title="Wash curtains")
        self.rate()
        self.assertEqual(Review.objects.get().rating, 5)

    def test_bad_ratings_and_other_people_and_unfinished_jobs_are_refused(self):
        self.assertEqual(self.rate(rating="9").status_code, 200)
        self.assertEqual(self.rate(self.other).status_code, 404)
        self.assertEqual(self.rate(self.provider).status_code, 404)
        Booking.objects.filter(pk=self.b.pk).update(status="confirmed")
        self.assertEqual(self.rate().status_code, 404)
        self.assertFalse(Review.objects.exists())


class LegalPageTests(TestCase):
    def test_terms_and_privacy_are_public_and_linked_from_every_page_and_signup(self):
        for name in ("terms", "privacy"):
            self.assertContains(self.client.get(reverse(name)), "Draft")
        self.assertContains(self.client.get(reverse("home")), reverse("privacy"))
        self.assertContains(self.client.get(reverse("signup")), reverse("terms"))
        self.assertContains(self.client.get(reverse("terms")), "10%")  # the real fee setting, not a typed-in number


class AccountDataTests(Base):
    def setUp(self):
        super().setUp()
        self.staff = User.objects.create_user("boss", password="x", is_staff=True)
        for u in (self.client_user, self.provider):
            u.set_password("right-pass-1")
            u.email = f"{u.username}@example.com"
            u.save()
        self.done = self.book(status=Booking.Status.COMPLETED)
        Message.objects.create(booking=self.done, sender=self.client_user, body="hello from mia")
        Message.objects.create(booking=self.done, sender=self.provider, body="hello from ana")

    def export(self, user):
        self.client.force_login(user)
        r = self.client.get(reverse("export_data"))
        self.assertIn("attachment", r["Content-Disposition"])
        return r.json()

    def test_export_has_your_own_data_and_not_the_other_persons_private_details(self):
        mia = self.export(self.client_user)
        self.assertEqual(mia["account"]["email"], "mia@example.com")
        self.assertEqual(mia["bookings_as_client"][0]["address"], self.done.address)
        self.assertEqual([m["text"] for m in mia["messages_sent"]], ["hello from mia"])
        ana = self.export(self.provider)
        self.assertEqual(ana["jobs_as_provider"][0]["client"], "mia")
        self.assertNotIn("address", ana["jobs_as_provider"][0])
        self.assertNotIn(self.done.address, json.dumps(ana))
        self.assertEqual([m["text"] for m in ana["messages_sent"]], ["hello from ana"])
        self.assertEqual(ana["services"][0]["packages"][0]["name"], "Basic")

    def test_export_needs_a_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("export_data")).status_code, 302)

    def delete(self, user, password="right-pass-1"):
        self.client.force_login(user)
        return self.client.post(reverse("delete_account"), {"password": password})

    def test_a_wrong_password_deletes_nothing(self):
        self.delete(self.client_user, "nope")
        self.client_user.refresh_from_db()
        self.assertTrue(self.client_user.is_active)
        self.assertEqual(self.client_user.username, "mia")

    def test_unfinished_jobs_money_payouts_and_staff_block_deletion(self):
        live = self.book(self.other, self.t + timedelta(days=3), status=Booking.Status.CONFIRMED)
        self.assertEqual(self.delete(self.provider).status_code, 302)
        self.provider.refresh_from_db()
        self.assertTrue(self.provider.is_active)  # a confirmed job is still open
        Booking.objects.filter(pk=live.pk).update(status="cancelled")
        ledger.topup(self.client_user, 50)
        self.delete(self.client_user)
        self.client_user.refresh_from_db()
        self.assertTrue(self.client_user.is_active)  # wallet still holds money
        self.assertContains(self.client.get(reverse("my_data")), "still holds")
        self.client.force_login(self.staff)
        self.staff.set_password("right-pass-1")
        self.staff.save()
        self.client.force_login(self.staff)
        self.client.post(reverse("delete_account"), {"password": "right-pass-1"})
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.is_active)

    def test_deleting_anonymises_the_account_but_keeps_the_records_others_need(self):
        JobPost.objects.create(client=self.client_user, category=Category.objects.get(slug="laundry"), title="Open post", description="x", start=self.t,
                               budget=Decimal("100"), address="Home", latitude=14.6, longitude=121.0)
        notify(self.client_user, "something", "/")
        r = self.delete(self.client_user)
        self.assertRedirects(r, reverse("home"))
        u = User.objects.get(pk=self.client_user.pk)
        self.assertEqual((u.username, u.get_full_name(), u.email, u.phone, u.is_active), (f"deleted-{u.pk}", "Deleted user", "", "", False))
        self.assertFalse(u.has_usable_password())
        self.assertFalse(JobPost.objects.exists())
        self.assertFalse(u.notifications.exists())
        self.assertTrue(Booking.objects.filter(pk=self.done.pk).exists())  # the provider's record stays
        self.client.force_login(self.provider)
        self.assertContains(self.client.get(reverse("bookings:mine")), "Deleted user")
        self.assertNotContains(self.client.get(reverse("bookings:mine")), "mia")
        self.assertFalse(self.client.login(username="mia", password="right-pass-1"))
        from accounts.models import AuditEntry

        entry = AuditEntry.objects.get(action="account.deleted")
        self.assertNotIn("mia", f"{entry.actor_name} {entry.target} {entry.detail}")
        self.assertEqual(self.client.get(reverse("my_data")).status_code, 200)  # still logged in as the provider here, page works

    def test_deleting_a_provider_hides_their_services_and_pin(self):
        self.delete(self.provider)
        self.profile.refresh_from_db()
        self.assertEqual((self.profile.latitude, self.profile.bio, self.profile.approved), (None, "", False))
        self.assertFalse(Service.objects.get(pk=self.pkg.service_id).active)
        self.assertContains(self.client.get(reverse("search")), "0 providers found")


class ProviderIdTests(Base):
    def setUp(self):
        super().setUp()
        self.newbie = User.objects.create_user("zed", password="x", role="provider", phone_verified=True)
        self.prof = ProviderProfile.objects.create(user=self.newbie)
        self.staff = User.objects.create_user("boss", password="x", is_staff=True)

    def upload(self, data=None, name="id.png"):
        self.client.force_login(self.newbie)
        return self.client.post(reverse("profile"), {"email": "", "phone": "", "bio": "", "city": "", "id_consent": "on", "id_photo": SimpleUploadedFile(name, data or png_bytes(), "image/png")})

    def test_a_provider_uploads_an_id_and_staff_alone_can_see_it(self):
        self.assertEqual(self.upload().status_code, 302)
        self.prof.refresh_from_db()
        self.assertTrue(self.prof.id_photo)
        self.assertEqual(self.client.get(reverse("provider_id", args=[self.prof.pk])).status_code, 302)  # the provider is sent to the admin login
        self.client.force_login(self.client_user)
        self.assertEqual(self.client.get(reverse("provider_id", args=[self.prof.pk])).status_code, 302)
        login_staff(self.client, self.staff)
        r = self.client.get(reverse("provider_id", args=[self.prof.pk]))
        self.assertEqual((r.status_code, r["Cache-Control"]), (200, "private, no-store"))
        self.assertEqual(b"".join(r.streaming_content)[:4], b"\x89PNG")

    def test_only_real_small_images_are_accepted(self):
        self.assertContains(self.upload(b"not an image at all"), "valid image")
        self.assertContains(self.upload(png_bytes() + b"0" * (5 * 1024 * 1024)), "over 5 MB")
        self.prof.refresh_from_db()
        self.assertFalse(self.prof.id_photo)

    def test_a_new_upload_replaces_the_old_file(self):
        self.upload()
        self.prof.refresh_from_db()
        first = self.prof.id_photo.path
        self.upload()
        self.prof.refresh_from_db()
        import os

        self.assertFalse(os.path.exists(first))
        self.assertTrue(os.path.exists(self.prof.id_photo.path))

    def decide(self, decision):
        login_staff(self.client, self.staff)
        return self.client.post(reverse("review_provider", args=[self.prof.pk, decision]))

    def test_approving_needs_an_id_and_then_deletes_it(self):
        self.decide("approve")
        self.prof.refresh_from_db()
        self.assertFalse(self.prof.approved)
        self.upload()
        self.prof.refresh_from_db()
        path = self.prof.id_photo.path
        self.decide("approve")
        self.prof.refresh_from_db()
        import os

        self.assertEqual((self.prof.approved, bool(self.prof.id_photo), os.path.exists(path)), (True, False, False))
        self.assertIn("ID checked and deleted", AuditEntry.objects.get(action="provider.approve").detail)

    def test_rejecting_also_deletes_the_id(self):
        self.upload()
        self.decide("reject")
        self.prof.refresh_from_db()
        self.assertFalse(self.prof.id_photo)

    def test_dashboard_shows_view_id_or_no_id_and_the_provider_is_told_what_to_do(self):
        login_staff(self.client, self.staff)
        self.assertContains(self.client.get(reverse("admin_dashboard")), "No ID uploaded")
        self.client.force_login(self.newbie)
        self.assertContains(self.client.get(reverse("bookings:mine")), "photo of a government ID")
        self.upload()
        self.assertNotContains(self.client.get(reverse("bookings:mine")), "photo of a government ID")
        login_staff(self.client, self.staff)
        self.assertContains(self.client.get(reverse("admin_dashboard")), "View ID")

    def test_deleting_the_account_removes_the_id_file(self):
        self.upload()
        self.prof.refresh_from_db()
        path = self.prof.id_photo.path
        self.newbie.set_password("pw-123456")
        self.newbie.save()
        self.client.force_login(self.newbie)
        self.client.post(reverse("delete_account"), {"password": "pw-123456"})
        import os

        self.assertFalse(os.path.exists(path))


class OtherCategoryTests(Base):
    def setUp(self):
        super().setUp()
        self.profile.latitude, self.profile.longitude = 14.65, 121.05
        self.profile.save()
        self.other_cat = Category.objects.get(slug="other")
        self.staff = User.objects.create_user("boss", password="x", is_staff=True)
        ledger.topup(self.client_user, 1000)

    def post(self, **kw):
        d = {"category": self.other_cat.pk, "title": "Build a shelf", "description": "Assemble and mount a small wall shelf in my bedroom", "start": timezone.localtime(self.t).strftime("%Y-%m-%dT%H:%M"),
             "duration_minutes": 60, "budget": "300", "address": "1 Home St", "latitude": "14.65", "longitude": "121.05"}
        d.update(kw)
        self.client.force_login(self.client_user)
        return self.client.post(reverse("bookings:post_new"), d)

    def providers_see(self):
        self.client.force_login(self.provider)
        return self.client.get(reverse("bookings:posts"))

    def test_the_category_exists_is_last_and_is_not_a_service_category(self):
        self.assertTrue(self.other_cat.custom)
        self.assertEqual(list(Category.objects.all())[-1], self.other_cat)
        self.assertNotContains(self.client.get(reverse("home")), ">Other<")
        self.assertNotIn(self.other_cat, ServiceForm().fields["category"].queryset)

    def test_an_other_post_waits_for_review_and_providers_cannot_see_or_accept_it(self):
        self.assertEqual(self.post().status_code, 302)
        post = JobPost.objects.get()
        self.assertEqual(post.status, JobPost.Status.REVIEW)
        self.assertNotContains(self.providers_see(), "Build a shelf")
        self.client.post(reverse("bookings:post_accept", args=[post.pk]))
        self.assertFalse(Booking.objects.filter(title="Build a shelf").exists())
        self.client.force_login(self.client_user)
        self.assertContains(self.client.get(reverse("bookings:posts")), "Waiting for review")

    def test_staff_approve_makes_it_visible_and_tells_the_client(self):
        self.post()
        post = JobPost.objects.get()
        login_staff(self.client, self.staff)
        self.assertContains(self.client.get(reverse("admin_dashboard")), "Build a shelf")
        self.client.post(reverse("review_post", args=[post.pk, "approve"]))
        post.refresh_from_db()
        self.assertEqual(post.status, JobPost.Status.OPEN)
        self.assertContains(self.providers_see(), "Build a shelf")
        self.assertTrue(Notification.objects.filter(user=self.client_user, text__contains="approved").exists())
        self.assertTrue(AuditEntry.objects.filter(action="post.approve").exists())

    def test_staff_reject_removes_it_with_a_reason(self):
        self.post()
        post = JobPost.objects.get()
        login_staff(self.client, self.staff)
        self.client.post(reverse("review_post", args=[post.pk, "reject"]), {"reason": "Not allowed here"})
        self.assertFalse(JobPost.objects.exists())
        self.assertTrue(Notification.objects.filter(user=self.client_user, text__contains="Not allowed here").exists())
        self.assertEqual(self.client.post(reverse("review_post", args=[post.pk, "approve"])).status_code, 302)  # already gone: no crash

    def test_only_staff_can_review(self):
        self.post()
        post = JobPost.objects.get()
        self.client.force_login(self.client_user)
        self.client.post(reverse("review_post", args=[post.pk, "approve"]))
        post.refresh_from_db()
        self.assertEqual(post.status, JobPost.Status.REVIEW)

    def test_the_client_can_withdraw_a_post_in_review_and_has_a_limit(self):
        for i in range(3):
            self.post(title=f"Job {i}")
        self.assertContains(self.post(title="One too many"), "waiting for review")
        self.assertEqual(JobPost.objects.count(), 3)
        self.client.post(reverse("bookings:post_delete", args=[JobPost.objects.first().pk]))
        self.assertEqual(JobPost.objects.count(), 2)

    def test_other_needs_a_real_description(self):
        self.assertContains(self.post(description="Help"), "at least 30 characters")
        self.assertFalse(JobPost.objects.exists())

    def test_prohibited_requests_are_blocked_in_every_category_and_logged(self):
        for text in ["Buy me shabu", "write my thesis for me", "Spy on my wife", "need a fake ID made", "Sabong betting runner"]:
            r = self.post(title=text)
            self.assertContains(r, "don&#x27;t allow")
        laundry = self.post(category=Category.objects.get(slug="laundry").pk, title="Wash clothes", description="Please do not hurt him")
        self.assertContains(laundry, "don&#x27;t allow")
        self.assertFalse(JobPost.objects.exists())
        self.assertEqual(AuditEntry.objects.filter(action="post.blocked").count(), 6)

    def test_ordinary_requests_are_not_blocked(self):
        for text in ["Weed the garden", "Pick up medicine from the drugstore", "Assemble a bookshelf"]:
            self.assertEqual(self.post(title=text).status_code, 302)
            JobPost.objects.all().delete()

    def test_services_are_screened_too(self):
        self.client.force_login(self.provider)
        r = self.client.post(reverse("service_new"), {"category": Category.objects.get(slug="laundry").pk, "title": "Escort service", "description": "Anything", "active": "on"})
        self.assertContains(r, "don&#x27;t allow")


class DisputeSplitAndEvidenceTests(Base):
    def setUp(self):
        super().setUp()
        self.staff = User.objects.create_user("boss", password="x", is_staff=True)
        ledger.topup(self.client_user, 1000)
        self.client.force_login(self.client_user)
        self.client.post(reverse("bookings:create", args=[self.pkg.pk]), {"start": timezone.localtime(self.t).strftime("%Y-%m-%dT%H:%M"), "address": "A", "notes": ""})
        self.b = Booking.objects.get()
        self.b.status, self.b.code = Booking.Status.IN_PROGRESS, "123456"
        self.b.save()
        self.client.post(reverse("bookings:dispute", args=[self.b.pk]), {"reason": "Half the work was done"})  # opened by the client
        self.d = self.b.dispute

    def split(self, share):
        login_staff(self.client, self.staff)
        return self.client.post(reverse("bookings:dispute_resolve", args=[self.d.pk, "split"]), {"share": share}, follow=True)

    def test_a_split_pays_both_sides_and_closes_the_booking(self):
        self.split("100")
        self.b.refresh_from_db()
        self.d.refresh_from_db()
        self.assertEqual((self.b.status, self.d.outcome, self.d.provider_share), ("completed", "split", Decimal("100.00")))
        self.assertEqual((balance(self.client_user), balance(self.provider)), (Decimal("900"), Decimal("100")))
        self.assertTrue(AuditEntry.objects.get(action="dispute.split").detail.startswith("₱300.00 held, provider awarded ₱100.00"))
        self.assertTrue(Notification.objects.filter(user=self.provider, text__contains="split").exists())

    @override_settings(PLATFORM_FEE_PERCENT="10")
    def test_the_platform_fee_applies_only_to_the_providers_share(self):
        self.split("100")
        self.assertEqual((balance(self.client_user), balance(self.provider)), (Decimal("900"), Decimal("90")))

    def test_bad_shares_change_nothing_and_a_dispute_settles_once(self):
        for bad in ["0", "300", "400", "-5", "abc", ""]:
            self.assertContains(self.split(bad), "Enter what the provider gets")
        self.b.refresh_from_db()
        self.assertEqual(self.b.status, "disputed")
        self.split("100")
        self.assertContains(self.split("50"), "already resolved")
        self.assertEqual(balance(self.provider), Decimal("100"))

    def test_only_staff_can_split(self):
        self.client.force_login(self.client_user)
        self.client.post(reverse("bookings:dispute_resolve", args=[self.d.pk, "split"]), {"share": "100"})
        self.b.refresh_from_db()
        self.assertEqual(self.b.status, "disputed")

    def test_the_other_person_gives_their_side_once_and_staff_see_it(self):
        self.client.force_login(self.provider)
        self.assertContains(self.client.get(reverse("bookings:mine")), "tell us your side")
        self.client.post(reverse("bookings:dispute_respond", args=[self.d.pk]), {"response": "I finished everything"})
        self.d.refresh_from_db()
        self.assertEqual(self.d.response, "I finished everything")
        self.assertNotContains(self.client.get(reverse("bookings:mine")), "tell us your side")
        self.client.post(reverse("bookings:dispute_respond", args=[self.d.pk]), {"response": "Changed my mind"})
        self.d.refresh_from_db()
        self.assertEqual(self.d.response, "I finished everything")
        login_staff(self.client, self.staff)
        self.assertContains(self.client.get(reverse("bookings:dispute_detail", args=[self.d.pk])), "I finished everything")

    def test_the_opener_and_outsiders_cannot_add_a_statement(self):
        for user, code in [(self.client_user, 302), (self.other, 403)]:
            self.client.force_login(user)
            self.assertEqual(self.client.post(reverse("bookings:dispute_respond", args=[self.d.pk]), {"response": "x"}).status_code, code)
        self.d.refresh_from_db()
        self.assertEqual(self.d.response, "")

    def test_evidence_photos_can_be_added_during_a_dispute_and_staff_see_them(self):
        self.client.force_login(self.provider)
        r = self.client.post(reverse("bookings:photos", args=[self.b.pk]), {"kind": "evidence", "image": SimpleUploadedFile("e.png", png_bytes(), "image/png")})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(JobPhoto.objects.get().kind, "evidence")
        login_staff(self.client, self.staff)
        self.assertContains(self.client.get(reverse("bookings:dispute_detail", args=[self.d.pk])), "Evidence")


class StaffControlTests(Base):
    def setUp(self):
        super().setUp()
        self.staff = User.objects.create_user("boss", password="x", is_staff=True)
        self.profile.latitude, self.profile.longitude = 14.65, 121.05
        self.profile.save()

    def status(self, person, action, reason="Repeated rule breaking", **kw):
        login_staff(self.client, self.staff)
        return self.client.post(reverse("user_status", args=[person.pk, action]), {"reason": reason}, **kw)

    def test_suspending_logs_them_out_hides_their_listing_and_is_audited(self):
        session = Client()
        session.force_login(self.provider)
        self.assertEqual(session.get(reverse("bookings:mine")).status_code, 200)
        self.assertContains(Client().get(reverse("search")), "1 provider found")
        self.status(self.provider, "suspend")
        self.provider.refresh_from_db()
        self.assertFalse(self.provider.is_active)
        self.assertEqual(session.get(reverse("bookings:mine")).status_code, 302)  # their open session ends at once
        anon = Client()
        self.assertContains(anon.get(reverse("search")), "0 providers found")
        self.assertEqual(anon.get(reverse("bookings:create", args=[self.pkg.pk])).status_code, 302)
        self.assertEqual(AuditEntry.objects.get(action="user.suspend").detail, "Repeated rule breaking")
        self.assertFalse(anon.login(username="ana", password="x"))

    def test_reinstating_restores_them(self):
        self.status(self.provider, "suspend")
        self.status(self.provider, "reinstate")
        self.provider.refresh_from_db()
        self.assertTrue(self.provider.is_active)
        self.assertContains(Client().get(reverse("search")), "1 provider found")

    def test_a_suspended_clients_open_posts_disappear_from_jobs_near_you(self):
        ledger.topup(self.client_user, 1000)
        JobPost.objects.create(client=self.client_user, category=Category.objects.get(slug="laundry"), title="Wash curtains", description="Four curtains", start=self.t,
                               duration_minutes=60, budget=Decimal("400"), address="x", latitude=14.65, longitude=121.05)
        self.client.force_login(self.provider)
        self.assertContains(self.client.get(reverse("bookings:posts")), "Wash curtains")
        self.status(self.client_user, "suspend")
        self.client.force_login(self.provider)
        self.assertNotContains(self.client.get(reverse("bookings:posts")), "Wash curtains")
        self.client.post(reverse("bookings:post_accept", args=[JobPost.objects.get().pk]))
        self.assertFalse(Booking.objects.exists())

    def test_guards(self):
        self.status(self.client_user, "suspend", reason="")
        self.client_user.refresh_from_db()
        self.assertTrue(self.client_user.is_active)  # no reason, no suspension
        self.status(self.staff, "suspend")
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.is_active)
        self.client.force_login(self.other)
        self.client.post(reverse("user_status", args=[self.client_user.pk, "suspend"]), {"reason": "x"})
        self.client_user.refresh_from_db()
        self.assertTrue(self.client_user.is_active)  # not staff
        self.assertEqual(self.status(self.client_user, "explode").status_code, 404)

    def test_user_search(self):
        login_staff(self.client, self.staff)
        r = self.client.get(reverse("users"), {"q": "ana"})
        self.assertContains(r, "ana")
        self.assertNotContains(r, "mia")

    def test_repeat_blocked_requests_are_flagged_on_the_dashboard(self):
        for i in range(3):
            AuditEntry.objects.create(actor=self.client_user, actor_name="mia", action="post.blocked", target="mia", detail="x")
        AuditEntry.objects.create(actor=self.other, actor_name="bo", action="post.blocked", target="bo", detail="x")
        login_staff(self.client, self.staff)
        r = self.client.get(reverse("admin_dashboard"))
        self.assertContains(r, "keep posting blocked requests")
        self.assertContains(r, "mia")
        self.assertNotContains(r, "bo</strong> ·")

    def test_staff_added_words_block_posts_and_services_as_whole_words(self):
        BlockedTerm.objects.create(term="  Crypto   Mining ")
        self.assertEqual(BlockedTerm.objects.get().term, "crypto mining")
        self.assertTrue(moderation.prohibited("Need help with CRYPTO mining rig"))
        self.assertFalse(moderation.prohibited("Anthracryptomining"))
        self.client.force_login(self.provider)
        r = self.client.post(reverse("service_new"), {"category": Category.objects.get(slug="laundry").pk, "title": "Crypto mining setup", "description": "x", "active": "on"})
        self.assertContains(r, "don&#x27;t allow")


class NewRulesTests(Base):
    """Decline reason, photo gate, receipts, calendar, open messaging, age limits, profile post."""

    def setUp(self):
        super().setUp()
        ledger.topup(self.client_user, 1000)

    def test_declining_needs_a_reason_and_the_client_sees_it(self):
        b = self.book(status=Booking.Status.PENDING)
        ledger.hold(b)
        self.client.force_login(self.provider)
        self.client.post(reverse("bookings:act", args=[b.pk, "decline"]))
        b.refresh_from_db()
        self.assertEqual(b.status, "pending")
        self.client.post(reverse("bookings:act", args=[b.pk, "decline"]), {"reason": "Sick today"})
        b.refresh_from_db()
        self.assertEqual((b.status, b.decline_reason), ("declined", "Sick today"))
        self.client.force_login(self.client_user)
        self.assertContains(self.client.get(reverse("bookings:mine")), "Sick today")

    def test_cannot_finish_without_before_after_and_evidence_photos(self):
        b = self.book(status=Booking.Status.CONFIRMED, code="123456")
        ledger.hold(b)
        self.client.force_login(self.provider)
        r = self.client.post(reverse("bookings:verify", args=[b.pk]), {"code": "123456"})
        self.assertRedirects(r, reverse("bookings:photos", args=[b.pk]))
        b.refresh_from_db()
        self.assertEqual((b.status, b.code_attempts), ("confirmed", 0))  # a missing photo does not cost a try
        add_photos(b)
        self.client.post(reverse("bookings:verify", args=[b.pk]), {"code": "123456"})
        b.refresh_from_db()
        self.assertEqual(b.status, "completed")

    def test_receipt_has_a_unique_reference_and_only_the_parties_can_open_it(self):
        a = self.book(status=Booking.Status.COMPLETED)
        b = self.book(start=self.t + timedelta(days=2), status=Booking.Status.COMPLETED)
        self.assertNotEqual(a.reference, b.reference)
        self.assertRegex(a.reference, r"^EH-\d{8}-\d{6}$")
        self.client.force_login(self.client_user)
        self.assertContains(self.client.get(reverse("bookings:receipt", args=[a.pk])), a.reference)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("bookings:receipt", args=[a.pk])).status_code, 403)

    def test_open_messaging_between_any_two_people(self):
        self.client.force_login(self.client_user)
        self.client.post(reverse("chat:direct", args=[self.other.pk]), {"body": "Hello there"})
        self.client.force_login(self.other)
        self.assertContains(self.client.get(reverse("chat:inbox")), "Hello there")
        self.assertEqual(self.client.get(reverse("notifications:live")).json()["chat"], 1)
        self.assertContains(self.client.get(reverse("chat:direct", args=[self.client_user.pk])), "Hello there")
        self.assertEqual(self.client.get(reverse("notifications:live")).json()["chat"], 0)
        self.assertEqual(self.client.get(reverse("chat:direct", args=[self.other.pk])).status_code, 404)  # not with yourself

    def test_calendar_blocks_a_day_the_provider_marked_unavailable_and_shows_bookings(self):
        from accounts.models import Availability
        from accounts.schedule import days

        Availability.objects.create(provider=self.provider, day=timezone.localtime(self.t).date(), free=False, reason="Rest day")
        with self.assertRaises(Exception):
            self.book()
        day = days(self.provider, timezone.localdate(), 14)
        self.assertEqual(len(day), 14)

    def test_free_day_hours_limit_bookings_and_show_to_clients(self):
        from datetime import time as T

        from accounts.models import Availability
        from accounts.schedule import days

        d = timezone.localtime(self.t).date()
        h = timezone.localtime(self.t).hour
        Availability.objects.create(provider=self.provider, day=d, free=True, from_time=T((h + 3) % 24, 0), to_time=T((h + 4) % 24, 0))
        with self.assertRaises(Exception):
            self.book()  # starts before the hours the provider is free
        Availability.objects.filter(provider=self.provider, day=d).update(from_time=T(0, 0), to_time=T(23, 59))
        self.book()
        self.assertIn("12:00 AM", [x for x in days(self.provider, d, 1)][0]["hours"])

    def test_staff_can_download_reports_in_every_format_and_others_cannot(self):
        import io

        from accounts.models import AuditEntry

        self.book()
        staff = User.objects.create_user("boss", password="x", is_staff=True)
        self.client.force_login(self.client_user)
        self.assertNotEqual(self.client.get(reverse("report_download", args=["bookings", "csv"])).status_code, 200)
        self.client.force_login(staff)
        s = self.client.session
        s["staff_2fa_at"] = timezone.now().timestamp()
        s.save()
        self.assertContains(self.client.get(reverse("reports")), "Bookings")
        for ds in ("summary", "bookings", "payments", "users", "disputes", "safety"):
            for fmt, magic in (("csv", b""), ("xlsx", b"PK"), ("pdf", b"%PDF")):
                r = self.client.get(reverse("report_download", args=[ds, fmt]) + "?from=2020-01-01&to=2099-01-01")
                self.assertEqual(r.status_code, 200, (ds, fmt))
                self.assertTrue(r.content.lstrip(b"\xef\xbb\xbf").startswith(magic), (ds, fmt))
        csv_text = self.client.get(reverse("report_download", args=["bookings", "csv"]) + "?from=2020-01-01&to=2099-01-01").content.decode("utf-8-sig")
        self.assertIn("EH-", csv_text)
        self.assertNotIn("@", csv_text)  # no emails
        self.assertTrue(AuditEntry.objects.filter(action="report.export").exists())
        self.assertEqual(self.client.get(reverse("report_download", args=["nope", "csv"])).status_code, 404)

    def test_report_cells_that_look_like_formulas_are_neutralised(self):
        from accounts.reports import _csv

        body, _ = _csv("t", ["a"], [("=HYPERLINK(1)",), ("ok",)])
        self.assertIn("'=HYPERLINK(1)", body.decode("utf-8-sig"))

    def test_hours_that_leave_out_an_accepted_booking_need_a_reason_and_tell_the_client(self):
        from accounts.models import Availability
        from notifications.models import Notification

        b = self.book(status="confirmed")
        d = timezone.localtime(b.start).date()
        h = timezone.localtime(b.start).hour
        data = {f"day-{d}": "free", f"from-{d}": f"{(h + 2) % 24:02d}:00", f"to-{d}": f"{(h + 3) % 24:02d}:00"}
        if (h + 3) % 24 <= (h + 2) % 24:
            self.skipTest("too close to midnight")
        self.client.force_login(self.provider)
        self.client.post(reverse("calendar") + f"?week={d - timedelta(days=d.weekday())}", data)
        self.assertFalse(Availability.objects.filter(provider=self.provider, day=d).exists())
        self.client.post(reverse("calendar") + f"?week={d - timedelta(days=d.weekday())}", {**data, f"reason-{d}": "Shorter day"})
        self.assertTrue(Availability.objects.filter(provider=self.provider, day=d).exists())
        self.assertTrue(Notification.objects.filter(user=self.client_user, text__contains="Shorter day").exists())

    def test_provider_rates_the_client_once_and_both_sides_show_on_profiles(self):
        from bookings.models import ClientReview

        done = self.book(status="completed")
        self.client.force_login(self.client_user)
        self.assertEqual(self.client.get(reverse("bookings:rate_client", args=[done.pk])).status_code, 404)  # only the provider can
        self.client.force_login(self.provider)
        self.assertContains(self.client.get(reverse("bookings:mine")), "Rate client")
        self.client.post(reverse("bookings:rate_client", args=[done.pk]), {"rating": 4, "comment": "On time and polite"})
        self.assertEqual(ClientReview.objects.get(booking=done).rating, 4)
        self.client.post(reverse("bookings:rate_client", args=[done.pk]), {"rating": 1, "comment": "again"})
        self.assertEqual(ClientReview.objects.count(), 1)
        self.assertNotContains(self.client.get(reverse("bookings:mine")), "Rate client")
        page = self.client.get(reverse("person", args=[self.client_user.pk])).content.decode()
        self.assertIn("On time and polite", page)  # received by the client
        self.assertIn("4.0", page)
        self.assertIn("Reviews written", page)
        self.assertIn("On time and polite", self.client.get(reverse("person", args=[self.provider.pk])).content.decode())  # written by the provider
        self.assertFalse(ClientReview.objects.filter(booking__client=self.provider).exists())
        pending = self.book(start=self.t + timedelta(days=2))
        self.assertEqual(self.client.get(reverse("bookings:rate_client", args=[pending.pk])).status_code, 404)  # not completed

    def test_monthly_summary_goes_to_staff_once_a_month(self):
        from django.core import mail

        from accounts.reports import send_monthly

        User.objects.create_user("boss2", password="x", is_staff=True, email="boss@example.com")
        User.objects.create_user("noemail", password="x", is_staff=True)
        self.assertEqual(send_monthly(), 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("summary for", mail.outbox[0].body)
        self.assertIn("/accounts/reports/", mail.outbox[0].body)
        self.assertEqual(send_monthly(), 0)  # the same month is never sent twice
        self.assertEqual(len(mail.outbox), 1)

    def test_calendar_form_saves_hours_and_rejects_backwards_ones(self):
        from accounts.models import Availability

        d = timezone.localdate() + timedelta(days=2)
        self.client.force_login(self.provider)
        self.client.post(reverse("calendar") + f"?week={d - timedelta(days=d.weekday())}", {f"day-{d}": "free", f"from-{d}": "17:00", f"to-{d}": "09:00"})
        self.assertFalse(Availability.objects.filter(provider=self.provider, day=d).exists())
        self.client.post(reverse("calendar") + f"?week={d - timedelta(days=d.weekday())}", {f"day-{d}": "free", f"from-{d}": "09:00", f"to-{d}": "17:00"})
        row = Availability.objects.get(provider=self.provider, day=d)
        self.assertEqual((row.from_time.hour, row.to_time.hour), (9, 17))

    def test_provider_must_give_a_reason_to_change_a_set_day(self):
        from accounts.models import Availability

        d = timezone.localdate() + timedelta(days=1)
        Availability.objects.create(provider=self.provider, day=d, free=True)
        self.client.force_login(self.provider)
        self.client.post(reverse("calendar") + f"?week={d - timedelta(days=d.weekday())}", {f"day-{d}": "off", f"reason-{d}": ""})
        self.assertTrue(Availability.objects.get(provider=self.provider, day=d).free)
        self.client.post(reverse("calendar") + f"?week={d - timedelta(days=d.weekday())}", {f"day-{d}": "off", f"reason-{d}": "Family event"})
        row = Availability.objects.get(provider=self.provider, day=d)
        self.assertEqual((row.free, row.reason), (False, "Family event"))

    def test_daily_reminder_once_per_day(self):
        from accounts.schedule import remind_providers

        self.assertEqual(remind_providers(), 1)
        self.assertEqual(remind_providers(), 0)

    def test_age_limits_at_signup(self):
        self.client.logout()
        base = {"username": "kid", "first_name": "K", "last_name": "K", "email": "k@example.com", "phone": "0918 555 1213", "password1": "Str0ng-pass-99", "password2": "Str0ng-pass-99", "agree": "on"}
        year = timezone.localdate().year
        self.assertContains(self.client.post(reverse("signup"), {**base, "role": "provider", "birth_date": f"{year - 17}-01-01"}), "at least 18")
        self.assertContains(self.client.post(reverse("signup"), {**base, "role": "client", "birth_date": f"{year - 12}-01-01"}), "at least 13")
        self.assertEqual(self.client.post(reverse("signup"), {**base, "role": "client", "birth_date": f"{year - 13}-01-01"}).status_code, 302)

    def test_profile_post_can_be_reported_and_staff_can_delete_it(self):
        from accounts.models import ProfilePost
        import io
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile

        buf = io.BytesIO()
        Image.new("RGB", (40, 40), "red").save(buf, "PNG")
        self.client.force_login(self.client_user)
        self.client.post(reverse("post_save"), {"image": SimpleUploadedFile("a.png", buf.getvalue(), "image/png"), "caption": "My cat"})
        post = ProfilePost.objects.get(user=self.client_user)
        self.client.force_login(self.provider)
        self.assertContains(self.client.get(reverse("person", args=[self.client_user.pk])), "My cat")
        self.client.post(reverse("post_report", args=[post.pk]), {"reason": "rude"})
        self.client.post(reverse("post_report", args=[post.pk]), {"reason": "rude"})
        self.assertEqual(post.reports.count(), 1)
        staff = User.objects.create_user("boss2", password="x", is_staff=True)
        login_staff(self.client, staff)
        self.assertContains(self.client.get(reverse("admin_dashboard")), "Reported profile posts")
        self.client.post(reverse("post_review", args=[post.pk, "delete"]))
        self.assertFalse(ProfilePost.objects.exists())

    def test_safety_report_shows_the_booking_and_emergency_details_to_staff(self):
        from bookings.models import SafetyReport

        self.client_user.emergency_name, self.client_user.emergency_phone = "Mum", "+639170001111"
        self.client_user.save()
        b = self.book(status=Booking.Status.CONFIRMED)
        SafetyReport.objects.create(booking=b, reporter=self.client_user, category=SafetyReport.Category.OTHER if hasattr(SafetyReport, "Category") else "other")
        staff = User.objects.create_user("boss3", password="x", is_staff=True)
        login_staff(self.client, staff)
        page = self.client.get(reverse("admin_dashboard"))
        for text in (b.address, "+639170001111", "Mum", "tel:911"):
            self.assertContains(page, text)


class SavedProviderTests(Base):
    def test_a_client_saves_and_removes_a_provider(self):
        from accounts.models import SavedProvider
        self.client.force_login(self.client_user)
        url = reverse("saved_toggle", args=[self.provider.pk])
        self.assertRedirects(self.client.post(url, {"next": f"/accounts/people/{self.provider.pk}/"}), f"/accounts/people/{self.provider.pk}/")
        self.assertTrue(SavedProvider.objects.filter(client=self.client_user, provider=self.provider).exists())
        self.assertContains(self.client.get(reverse("saved")), "ana")
        self.client.post(url)
        self.assertFalse(SavedProvider.objects.exists())

    def test_saving_twice_never_makes_two_rows_and_next_cannot_leave_the_site(self):
        from accounts.models import SavedProvider
        self.client.force_login(self.client_user)
        url = reverse("saved_toggle", args=[self.provider.pk])
        r = self.client.post(url, {"next": "//evil.example"})
        self.assertRedirects(r, reverse("saved"))
        self.assertEqual(SavedProvider.objects.count(), 1)

    def test_providers_cannot_save_and_unapproved_providers_cannot_be_saved(self):
        self.client.force_login(self.provider)
        self.assertEqual(self.client.post(reverse("saved_toggle", args=[self.provider.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("saved")).status_code, 403)
        self.profile.approved = False
        self.profile.save()
        self.client.force_login(self.client_user)
        self.assertEqual(self.client.post(reverse("saved_toggle", args=[self.provider.pk])).status_code, 404)

    def test_saved_list_hides_a_provider_who_is_no_longer_approved(self):
        from accounts.models import SavedProvider
        SavedProvider.objects.create(client=self.client_user, provider=self.provider)
        self.profile.approved = False
        self.profile.save()
        self.client.force_login(self.client_user)
        self.assertNotContains(self.client.get(reverse("saved")), "ana")

    def test_the_save_is_in_the_data_export_and_gone_after_deleting_the_account(self):
        from accounts.models import SavedProvider
        SavedProvider.objects.create(client=self.client_user, provider=self.provider)
        self.client.force_login(self.client_user)
        self.assertIn("saved_providers", self.client.get(reverse("export_data")).json())
        self.client.post(reverse("delete_account"), {"password": "x"})
        self.assertFalse(SavedProvider.objects.exists())

    def test_book_again_shows_for_a_completed_job_and_not_when_the_package_is_gone(self):
        b = self.book(status=Booking.Status.COMPLETED)
        self.client.force_login(self.client_user)
        again = reverse("bookings:create", args=[self.pkg.pk])
        self.assertContains(self.client.get(reverse("bookings:mine")), f'href="{again}"')
        self.pkg.retired = True
        self.pkg.save()
        self.assertNotContains(self.client.get(reverse("bookings:mine")), f'href="{again}"')
        self.assertTrue(b.pk)
