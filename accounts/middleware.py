from django.conf import settings
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import urlencode

from . import twofa


class StaffTwoFactor:
    """Staff must enter an authenticator code (once per session) before they can open any staff-only page."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        u = request.user
        if settings.STAFF_2FA_REQUIRED and u.is_authenticated and u.is_staff and request.path.startswith(twofa.STAFF_PREFIXES) and not twofa.verified(request):
            return redirect(f"{reverse('staff_2fa')}?{urlencode({'next': request.get_full_path()})}")
        return self.get_response(request)
