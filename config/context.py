from django.conf import settings
from django.urls import reverse

from chat.models import Message


def site(request):
    """Available in every template: the product name and the bell's unread count."""
    ctx = {"SITE_NAME": settings.SITE_NAME, "PLATFORM_FEE_PERCENT": settings.PLATFORM_FEE_PERCENT, "SUPPORT_EMAIL": settings.SUPPORT_EMAIL, "DEMO_MODE": settings.DEMO_MODE, "EMAIL_LIVE": settings.EMAIL_LIVE, "CODE_BY_EMAIL": settings.CODE_CHANNEL == "email"}
    if request.user.is_authenticated:
        ctx["unread_count"] = request.user.notifications.filter(read=False).count()
        ctx["unread_chat"] = Message.unread_for(request.user).count()
    ctx["nav_tabs"] = _tabs(request.user, ctx.get("unread_chat", 0), getattr(request.resolver_match, "view_name", ""))
    return ctx


def _tabs(user, unread_chat, view):
    """The icon tabs in the top bar: (view name, icon, label, other views that light it up)."""
    tabs = [("search", "shop", "Browse services", ("detail", "provider"))]
    if user.is_authenticated:
        if user.is_provider:
            tabs += [("my_services", "tools", "My services", ("service_new", "service_edit")), ("bookings:posts", "geo-alt", "Jobs near you", ("bookings:post_new",)), ("bookings:jobs", "briefcase", "All jobs", ())]
        else:
            tabs.append(("bookings:posts", "megaphone", "Job posts", ("bookings:post_new",)))
        tabs += [("bookings:mine", "calendar-check", "My bookings", ()), ("chat:inbox", "chat-dots", "Messages", ("chat:thread",)), ("payments:wallet", "wallet2", "Payments", ())]
        if user.is_staff:
            tabs.append(("admin_dashboard", "shield-check", "Admin", ("users", "audit_log")))
    return [{"url": reverse(n), "icon": i, "label": label, "on": view == n or view in more, "badge": unread_chat if n == "chat:inbox" else 0} for n, i, label, more in tabs]
