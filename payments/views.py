from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from config.pagination import paginate

from . import ledger
from .forms import PayoutForm, TopUpForm
from .models import balance


@login_required
def wallet(request):
    provider = request.user.is_provider
    form = (PayoutForm if provider else TopUpForm)(request.POST or None)
    if form.is_valid():
        if not provider:
            ledger.topup(request.user, form.cleaned_data["amount"])
            messages.success(request, "Demo funds added.")
            return redirect("payments:wallet")
        if not request.user.phone_verified:
            messages.error(request, "Verify your phone number before asking for a payout.")
        elif not request.user.email_verified:
            messages.error(request, "Confirm your email address before asking for a payout (see your profile).")
        else:
            try:
                ledger.request_payout(request.user, form.cleaned_data["amount"], form.cleaned_data["pay_to"])
            except ledger.InsufficientFunds:
                form.add_error("amount", "That is more than your balance.")
            else:
                messages.success(request, "Payout requested. Our team sends it and marks it paid.")
                return redirect("payments:wallet")
    entries, query = paginate(request, request.user.ledger.select_related("booking"), size=20)
    ctx = {"form": form, "balance": balance(request.user), "entries": entries, "query": query}
    if provider:
        ctx["payouts"] = request.user.payouts.all()[:10]
    return render(request, "payments/wallet.html", ctx)
