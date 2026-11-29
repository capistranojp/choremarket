from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts.models import ProviderProfile, User
from bookings.models import Booking, Review
from catalog.models import Category, Package, Service
from payments import ledger
from payments.models import LedgerEntry


class Command(BaseCommand):
    help = "Create demo categories, providers and a client (password: demo12345)."

    def handle(self, *args, **opts):
        cats = {n: Category.objects.get_or_create(name=n, defaults={"slug": n.lower()})[0] for n in ["Laundry", "Groceries", "Cleaning", "Repairs", "Tutoring", "Delivery"]}
        Category.objects.update_or_create(slug="other", defaults={"name": "Other", "custom": True})
        client, _ = User.objects.get_or_create(username="client", defaults={"first_name": "Mia", "role": "client", "phone": "+639170000001", "phone_verified": True})
        client.set_password("demo12345"); client.phone, client.phone_verified = "+639170000001", True; client.email, client.email_verified = "client@example.com", True; client.save()
        for uname, name, cat, lat, lng in [("ana", "Ana", "Laundry", 14.65, 121.05), ("marco", "Marco", "Groceries", 14.58, 121.00), ("liza", "Liza", "Cleaning", 14.70, 121.10)]:
            u, _ = User.objects.get_or_create(username=uname, defaults={"first_name": name, "role": "provider", "phone": f"+63917000001{len(uname)}", "phone_verified": True})
            u.set_password("demo12345"); u.phone, u.phone_verified = f"+63917000001{len(uname)}", True; u.email, u.email_verified = f"{uname}@example.com", True; u.save()
            ProviderProfile.objects.update_or_create(user=u, defaults={"approved": True, "city": "Quezon City", "latitude": lat, "longitude": lng})
            svc, made = Service.objects.get_or_create(provider=u, category=cats[cat], title=f"{cat} by {name}", defaults={"description": f"Reliable {cat.lower()} help in your area."})
            if made:
                for n, price, mins in [("Basic", 300, 60), ("Standard", 450, 90), ("Premium", 700, 150)]:
                    Package.objects.create(service=svc, name=n, price=Decimal(price), duration_minutes=mins)
        pkg = Package.objects.filter(service__provider__username="ana").first()
        if not Booking.objects.exists():
            b = Booking.objects.create(client=client, package=pkg, start=timezone.now() - timedelta(days=2), address="Demo address", status="completed")
            Review.objects.create(booking=b, rating=5, comment="Neat and on time.")
        if not LedgerEntry.objects.exists():
            ledger.topup(client, 2000)
            b = Booking.objects.first()
            ledger.hold(b)
            ledger.release(b)
        self.stdout.write("Seeded. Logins: client / ana / marco / liza, password demo12345")
