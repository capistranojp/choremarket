from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from accounts.models import User

from .fees import fee_for
from .models import LedgerEntry as E, Payout, balance


class InsufficientFunds(Exception):
    pass


def _lock(user):
    # Serialises concurrent spends by one user on databases that support row locks.
    User.objects.select_for_update().get(pk=user.pk)


@transaction.atomic
def topup(user, amount):
    amount = Decimal(amount)
    if not Decimal("1") <= amount <= Decimal("10000"):
        raise ValueError("Top-up must be between 1 and 10,000.")
    E.objects.create(user=user, kind=E.Kind.TOPUP, amount=amount)


@transaction.atomic
def hold(booking):
    _lock(booking.client)
    price = booking.price
    if balance(booking.client) < price:
        raise InsufficientFunds
    E.objects.create(user=booking.client, booking=booking, kind=E.Kind.HOLD, amount=-price)


@transaction.atomic
def refund(booking, fee=Decimal("0")):
    """Return the held money to the client, minus a cancellation fee that goes to the provider."""
    if booking.ledger.filter(kind=E.Kind.HOLD).exists():
        E.objects.get_or_create(booking=booking, kind=E.Kind.REFUND, defaults={"user": booking.client, "amount": booking.price - fee})
        if fee:
            E.objects.get_or_create(booking=booking, kind=E.Kind.FEE, defaults={"user": booking.provider, "amount": fee})


@transaction.atomic
def release(booking, amount=None):
    """Pay the provider the held price, or just `amount` of it when staff split a dispute (the rest then goes back with split())."""
    amount = booking.price if amount is None else Decimal(amount)
    if booking.ledger.filter(kind=E.Kind.HOLD).exists():
        E.objects.get_or_create(booking=booking, kind=E.Kind.RELEASE, defaults={"user": booking.provider, "amount": amount})
        fee = fee_for(amount)
        if fee:
            E.objects.get_or_create(booking=booking, kind=E.Kind.COMMISSION, defaults={"user": booking.provider, "amount": -fee})


@transaction.atomic
def split(booking, provider_share):
    """A dispute settled part-way: the provider gets provider_share (minus the platform fee on it), the client gets the rest back."""
    share = Decimal(provider_share)
    if not Decimal("0") < share < booking.price:
        raise ValueError("The provider's share must be more than 0 and less than the price.")
    if booking.ledger.filter(kind=E.Kind.HOLD).exists():
        E.objects.get_or_create(booking=booking, kind=E.Kind.REFUND, defaults={"user": booking.client, "amount": booking.price - share})
        release(booking, share)


@transaction.atomic
def request_payout(user, amount, pay_to):
    amount = Decimal(amount)
    if amount < Decimal(settings.MIN_PAYOUT):
        raise ValueError(f"The smallest payout is ₱{settings.MIN_PAYOUT}.")
    _lock(user)
    if balance(user) < amount:
        raise InsufficientFunds
    payout = Payout.objects.create(provider=user, amount=amount, pay_to=pay_to)
    E.objects.create(user=user, payout=payout, kind=E.Kind.PAYOUT, amount=-amount)
    return payout


@transaction.atomic
def settle_payout(payout_id, paid, by, reference=""):
    """Staff mark a payout paid, or reject it and give the money back. Returns None if it was already settled."""
    payout = Payout.objects.select_for_update().get(pk=payout_id)
    if payout.status != Payout.Status.REQUESTED:
        return None
    payout.status = Payout.Status.PAID if paid else Payout.Status.REJECTED
    payout.reference, payout.handled_by, payout.handled_at = reference[:80], by, timezone.now()
    payout.save()
    if not paid:
        E.objects.create(user=payout.provider, payout=payout, kind=E.Kind.PAYOUT_BACK, amount=payout.amount)
    return payout
