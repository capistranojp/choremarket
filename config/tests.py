from django.test import TestCase


class ReferrerPolicyTests(TestCase):
    def test_other_sites_get_the_origin(self):
        # OpenStreetMap's tile servers answer 403 without a Referer, which Django's default "same-origin" policy strips.
        r = self.client.get("/", secure=True)
        self.assertEqual(r.headers["Referrer-Policy"], "strict-origin-when-cross-origin")


class HardeningAndLegalTests(TestCase):
    def test_csp_forbids_inline_scripts(self):
        csp = self.client.get("/").headers["Content-Security-Policy"]
        self.assertIn("script-src", csp)
        self.assertNotIn("unsafe-inline", csp.split("script-src")[1].split(";")[0])

    def test_pages_have_no_inline_script_blocks(self):
        for url in ("/", "/accounts/login/", "/accounts/signup/", "/terms/", "/refunds/", "/cookies/", "/about/"):
            html = self.client.get(url).content.decode()
            self.assertNotRegex(html, r"<script(?![^>]*\bsrc=)[^>]*>", url)

    def test_healthz_answers_ok_and_reveals_nothing(self):
        r = self.client.get("/healthz")
        self.assertEqual((r.status_code, r.content), (200, b"ok"))

    def test_legal_pages_render_and_footer_links_them(self):
        for url in ("/terms/", "/privacy/", "/refunds/", "/cookies/", "/about/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        home = self.client.get("/").content.decode()
        for url in ("/refunds/", "/cookies/", "/about/"):
            self.assertIn(f'href="{url}"', home)

    def test_skip_link_targets_the_main_landmark(self):
        html = self.client.get("/").content.decode()
        self.assertIn('href="#main"', html)
        self.assertIn('id="main"', html)
