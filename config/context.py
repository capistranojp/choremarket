from django.conf import settings
from django.urls import reverse
from django.utils.translation import gettext as _

from chat.models import Message


def site(request):
    """Available in every template: the product name and the bell's unread count."""
    ctx = {"SITE_NAME": settings.SITE_NAME, "PLATFORM_FEE_PERCENT": settings.PLATFORM_FEE_PERCENT, "SUPPORT_EMAIL": settings.SUPPORT_EMAIL, "BUSINESS_NAME": settings.BUSINESS_NAME, "BUSINESS_ADDRESS": settings.BUSINESS_ADDRESS, "BUSINESS_REGISTRATION": settings.BUSINESS_REGISTRATION, "DEMO_MODE": settings.DEMO_MODE, "EMAIL_LIVE": settings.EMAIL_LIVE, "CODE_BY_EMAIL": settings.CODE_CHANNEL == "email"}
    if request.user.is_authenticated:
        ctx["unread_count"] = request.user.notifications.filter(read=False).count()
        ctx["unread_chat"] = Message.unread_for(request.user).count()
    ctx["nav_tabs"] = _tabs(request.user, ctx.get("unread_chat", 0), getattr(request.resolver_match, "view_name", ""))
    return ctx


def _tabs(user, unread_chat, view):
    """Sidebar links: (view name, icon, label, other views that light it up). The first four marked "bottom" also sit in the phone's bottom bar."""
    tabs = [("search", "shop", "Browse services", ("detail", "provider"), True)]
    if user.is_authenticated:
        if user.is_provider:
            tabs += [("bookings:posts", "geo-alt", "Jobs near you", ("bookings:post_new",), True), ("bookings:jobs", "briefcase", "All jobs", (), False), ("my_services", "tools", "My services", ("service_new", "service_edit"), False), ("calendar", "calendar3", "My calendar", (), False)]
        else:
            tabs += [("bookings:posts", "megaphone", "Job posts", ("bookings:post_new",), True), ("saved", "heart", "Saved providers", (), False)]
        tabs += [("bookings:mine", "calendar-check", "My bookings", ("bookings:receipt",), True), ("chat:inbox", "chat-dots", "Messages", ("chat:thread", "chat:direct"), True), ("payments:wallet", "wallet2", "Payments", (), False)]
        if user.is_staff:
            tabs.append(("admin_dashboard", "shield-check", "Admin", ("users", "audit_log"), False))
    tabs.append(("help", "question-circle", "Help", (), False))
    short = {"Browse services": "Browse", "Jobs near you": "Jobs", "My bookings": "Bookings"}
    return [{"url": reverse(n), "icon": i, "label": _(label), "on": view == n or view in more, "badge": unread_chat if n == "chat:inbox" else 0, "key": "chat" if n == "chat:inbox" else "", "bottom": bottom, "short": _(short.get(label, label))} for n, i, label, more, bottom in tabs]
