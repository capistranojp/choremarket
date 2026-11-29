from django.core.management.base import BaseCommand, CommandError

from accounts import audit
from accounts.models import StaffDevice


class Command(BaseCommand):
    help = "Remove a staff member's authenticator device (lost phone). They set up a new one at their next admin visit."

    def add_arguments(self, parser):
        parser.add_argument("username")

    def handle(self, username, **opts):
        deleted, _ = StaffDevice.objects.filter(user__username=username).delete()
        if not deleted:
            raise CommandError(f"{username} has no authenticator device.")
        audit.log(None, "2fa.reset", username, "from the server command line")
        self.stdout.write(f"Removed the device for {username}.")
