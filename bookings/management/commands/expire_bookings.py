from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from accounts import throttle
from bookings.models import Booking
from django.urls import reverse
from notifications.service import notify
from payments import ledger


class Command(BaseCommand):
    help = "Expire pending requests the provider has not answered within 24 hours, and refund them. Run hourly (cron)."

    def handle(self, *args, **opts):
        stale = Booking.objects.filter(status=Booking.Status.PENDING, created__lt=timezone.now() - timedelta(hours=24))
        n = 0
        for b in stale:
            with transaction.atomic():
                b.status = Booking.Status.EXPIRED
                b.save()
                ledger.refund(b)
                notify(b.client, f"Your request for {b.title} expired because the provider did not reply. Your payment was returned.", reverse("bookings:mine"))
            n += 1
        self.stdout.write(f"Expired {n} booking(s). Cleared {throttle.purge()} old rate-limit counter(s).")
