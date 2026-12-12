from django.test import TestCase
from django.urls import reverse


class SearchHtmxTests(TestCase):
    def test_boosted_nav_link_gets_the_whole_page(self):
        # A boosted link sends HX-Request too. It once got only the results list, which broke the page.
        r = self.client.get(reverse("search"), headers={"HX-Request": "true", "HX-Boosted": "true", "HX-Target": "body"})
        self.assertContains(r, "<h1")

    def test_filter_change_gets_only_the_results(self):
        r = self.client.get(reverse("search"), headers={"HX-Request": "true", "HX-Target": "results"})
        self.assertNotContains(r, "<h1")
        self.assertContains(r, 'class="results"')


class HomeTrustTests(TestCase):
    def test_home_explains_the_safety_steps_and_offers_post_a_job(self):
        r = self.client.get(reverse("home"))
        self.assertContains(r, "keeps every job safe")
        self.assertContains(r, reverse("bookings:post_new"))
        self.assertContains(r, reverse("signup"))  # anonymous visitors can create an account from the panel

    def test_stars_show_only_from_three_reviews(self):
        from datetime import timedelta
        from decimal import Decimal
        from django.contrib.auth import get_user_model
        from django.utils import timezone
        from accounts.models import ProviderProfile
        from bookings.models import Booking, Review
        from catalog.models import Category, Package, Service

        User = get_user_model()
        pro = User.objects.create_user("pro", password="x", role="provider")
        ProviderProfile.objects.create(user=pro, approved=True)
        svc = Service.objects.create(provider=pro, category=Category.objects.create(name="Cleaning", slug="cleaning"), title="Tidy", description="d")
        pkg = Package.objects.create(service=svc, name="Basic", price=Decimal("300"), duration_minutes=60)
        client = User.objects.create_user("mia", password="x")

        def review():
            b = Booking.objects.create(client=client, package=pkg, start=timezone.now() + timedelta(days=len(Review.objects.all()) + 1), address="A")
            Booking.objects.filter(pk=b.pk).update(status=Booking.Status.COMPLETED)
            Review.objects.create(booking=b, rating=5)

        review()
        self.assertNotContains(self.client.get(reverse("home")), "\u2605")
        review(), review()
        self.assertContains(self.client.get(reverse("home")), "\u2605")


class HelpAndEmptyStateTests(TestCase):
    def test_help_page_is_public_and_linked_everywhere(self):
        r = self.client.get(reverse("home"))
        self.assertContains(r, reverse("help"), count=3)  # sidebar, footer, "Read the full guide"
        h = self.client.get(reverse("help"))
        self.assertContains(h, "6-digit code")
        self.assertContains(h, "I need help")

    def test_empty_home_speaks_to_the_public_not_the_admin(self):
        r = self.client.get(reverse("home"))
        self.assertContains(r, "Categories are coming soon.")
        self.assertNotContains(r, "in the admin")
        self.assertContains(r, "?role=provider")

    def test_staff_still_get_the_admin_hint(self):
        from django.contrib.auth import get_user_model
        self.client.force_login(get_user_model().objects.create_user("boss", password="x", is_staff=True))
        self.assertContains(self.client.get(reverse("home")), "Add some in the admin.")

    def test_provider_link_preselects_the_role(self):
        self.assertContains(self.client.get(reverse("signup") + "?role=provider"), 'value="provider" selected')
