from django import forms
from django.conf import settings


class TopUpForm(forms.Form):
    amount = forms.DecimalField(min_value=1, max_value=10000, decimal_places=2, label="Add demo funds (₱)")


class PayoutForm(forms.Form):
    amount = forms.DecimalField(min_value=int(settings.MIN_PAYOUT), max_value=100000, decimal_places=2, label="Amount to take out (₱)")
    pay_to = forms.CharField(max_length=120, label="Send it to", help_text="Your GCash number or bank account, e.g. GCash 0917 123 4567.")
