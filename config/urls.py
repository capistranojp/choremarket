from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.views.generic import TemplateView
from django.urls import include, path, re_path
from django.views.static import serve

from . import cron

urlpatterns = [
    path("i18n/", include("django.conf.urls.i18n")),  # set_language: the English/Filipino switch in the footer
    path("terms/", TemplateView.as_view(template_name="legal/terms.html"), name="terms"),
    path("privacy/", TemplateView.as_view(template_name="legal/privacy.html"), name="privacy"),
    path("refunds/", TemplateView.as_view(template_name="legal/refunds.html"), name="refunds"),
    path("cookies/", TemplateView.as_view(template_name="legal/cookies.html"), name="cookies"),
    path("help/", TemplateView.as_view(template_name="help.html"), name="help"),
    path("about/", TemplateView.as_view(template_name="legal/about.html"), name="about"),
    path("cron/expire/", cron.expire),
    path("healthz", cron.healthz),
    path("admin/", admin.site.urls),
    path("accounts/", include("accounts.urls")),
    path("payments/", include("payments.urls")),
    path("notifications/", include("notifications.urls")),
    path("chat/", include("chat.urls")),
    path("bookings/", include("bookings.urls")),
    path("", include("catalog.urls")),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

if settings.DEMO_MODE and not settings.DEBUG:
    # shortcut: Django serving uploads is slow and the free host's disk is wiped on restart; real use needs object storage.
    urlpatterns.append(re_path(r"^media/(?P<path>.*)$", serve, {"document_root": settings.MEDIA_ROOT}))
