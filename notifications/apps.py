from django.apps import AppConfig
from django.contrib.auth.signals import user_logged_out


def forget_phones(sender, user, **kwargs):
    # Signing out must stop alerts on that phone. The app registers again on the next sign-in, and on every page load for any phone still signed in.
    if user is not None:
        user.push_devices.all().delete()


class NotificationsConfig(AppConfig):
    name = "notifications"

    def ready(self):
        user_logged_out.connect(forget_phones)
