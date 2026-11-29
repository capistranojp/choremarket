from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q, Sum


class LedgerEntry(models.Model):
    """Append-only mock ledger. A user's balance is the sum of their entries."""

    class Kind(models.TextChoices):
        TOPUP = "topup", "Top-up"
        HOLD = "hold", "Held for booking"
        REFUND = "refund", "Refund"
        RELEASE = "release", "Earnings"
        FEE = "fee", "Cancellation fee"
        COMMISSION = "commission", "Platform fee"
        PAYOUT = "payout", "Payout requested"
        PAYOUT_BACK = "payout_back", "Payout returned"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="ledger")
    booking = models.ForeignKey("bookings.Booking", null=True, blank=True, on_delete=models.PROTECT, related_name="ledger")
    payout = models.ForeignKey("payments.Payout", null=True, blank=True, on_delete=models.PROTECT, related_name="entries")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    amount = models.DecimalField(max_digits=10, decimal_places=2)  # signed
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created", "-id"]
        constraints = [
            # A booking is held, refunded and released at most once each, so retries cannot pay twice.
            models.UniqueConstraint(fields=["booking", "kind"], condition=Q(booking__isnull=False), name="one_entry_per_booking_kind"),
            # A payout is reserved once and returned at most once.
            models.UniqueConstraint(fields=["payout", "kind"], condition=Q(payout__isnull=False), name="one_entry_per_payout_kind"),
        ]


class Payout(models.Model):
    """A provider's request to take earnings out. The money is reserved in the ledger at once; staff pay it by hand and mark it paid, or reject it and the money returns."""

    class Status(models.TextChoices):
        REQUESTED = "requested", "Requested"
        PAID = "paid", "Paid"
        REJECTED = "rejected", "Returned"

    provider = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="payouts")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    pay_to = models.CharField(max_length=120)  # e.g. "GCash 0917 123 4567"; shortcut: free text, staff pay by hand until a payment provider is connected
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.REQUESTED)
    reference = models.CharField(max_length=80, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    handled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    handled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created", "-id"]


def balance(user):
    return user.ledger.aggregate(t=Sum("amount"))["t"] or Decimal("0")
