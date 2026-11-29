from django.test import TestCase


class ReferrerPolicyTests(TestCase):
    def test_other_sites_get_the_origin(self):
        # OpenStreetMap's tile servers answer 403 without a Referer, which Django's default "same-origin" policy strips.
        r = self.client.get("/", secure=True)
        self.assertEqual(r.headers["Referrer-Policy"], "strict-origin-when-cross-origin")
