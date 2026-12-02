import hmac
from io import StringIO

from django.conf import settings
from django.core.management import call_command
from django.http import Http404, HttpResponse

from accounts import reports, schedule, throttle


def expire(request):
    """Runs the hourly cleanup when an outside scheduler calls it with the secret (header X-Cron-Key, or ?key=). Hitting it also keeps a free host awake."""
    if not settings.CRON_SECRET:
        raise Http404
    ip = throttle.client_ip(request)
    given = request.headers.get("X-Cron-Key") or request.GET.get("key", "")
    if throttle.blocked(f"cron:{ip}", 10) or not hmac.compare_digest(given.encode(), settings.CRON_SECRET.encode()):
        throttle.record(f"cron:{ip}", throttle.HOUR)
        return HttpResponse("Forbidden", status=403, content_type="text/plain")
    out = StringIO()
    call_command("expire_bookings", stdout=out)
    out.write(f"calendar reminders sent: {schedule.remind_providers()}\n")
    out.write(f"monthly summary emails sent: {reports.send_monthly()}\n")
    return HttpResponse(out.getvalue(), content_type="text/plain")


def healthz(request):
    """For uptime monitors and the host's health check: 200 only if the database answers. Reveals nothing else."""
    from django.db import connection
    try:
        connection.ensure_connection()
    except Exception:
        return HttpResponse("down", status=503, content_type="text/plain")
    return HttpResponse("ok", content_type="text/plain")
