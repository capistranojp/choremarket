from decimal import Decimal

from django.conf import settings


def fee_for(price):
    """The platform's cut of a job price, rounded to centavos."""
    return (Decimal(price) * Decimal(settings.PLATFORM_FEE_PERCENT) / 100).quantize(Decimal("0.01"))
