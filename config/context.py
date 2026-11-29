from django.conf import settings

from chat.models import Message


def site(request):
    """Available in every template: the product name and the bell's unread count."""
    ctx = {"SITE_NAME": settings.SITE_NAME, "PLATFORM_FEE_PERCENT": settings.PLATFORM_FEE_PERCENT, "SUPPORT_EMAIL": settings.SUPPORT_EMAIL, "DEMO_MODE": settings.DEMO_MODE, "EMAIL_LIVE": settings.EMAIL_LIVE, "CODE_BY_EMAIL": settings.CODE_CHANNEL == "email"}
    if request.user.is_authenticated:
        ctx["unread_count"] = request.user.notifications.filter(read=False).count()
        ctx["unread_chat"] = Message.unread_for(request.user).count()
    return ctx
