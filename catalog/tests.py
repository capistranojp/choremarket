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
