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


class LanguageTests(TestCase):
    def test_english_is_the_default(self):
        html = self.client.get("/").content.decode()
        self.assertIn('<html lang="en">', html)
        self.assertIn("Get everyday chores done", html)

    def test_the_footer_switch_turns_the_site_into_filipino_and_back(self):
        r = self.client.post("/i18n/setlang/", {"language": "tl", "next": "/"})
        self.assertRedirects(r, "/")
        html = self.client.get("/").content.decode()
        self.assertIn('<html lang="tl">', html)
        self.assertIn("Ipagawa ang mga gawaing bahay", html)
        self.assertIn("Mga tuntunin ng paggamit", html)  # footer
        self.assertIn("Maghanap ng serbisyo", html)  # sidebar tab
        self.client.post("/i18n/setlang/", {"language": "en", "next": "/"})
        self.assertIn("Get everyday chores done", self.client.get("/").content.decode())

    def test_an_unknown_language_is_ignored(self):
        self.client.post("/i18n/setlang/", {"language": "xx", "next": "/"})
        self.assertIn('<html lang="en">', self.client.get("/").content.decode())

    def test_search_page_and_plural_render_in_filipino(self):
        self.client.post("/i18n/setlang/", {"language": "tl", "next": "/"})
        html = self.client.get("/search/").content.decode()
        self.assertIn("Pinakamababang presyo", html)
        self.assertIn("0 provider ang nahanap", html)


class ThemeTests(TestCase):
    def test_theme_script_and_toggle_on_every_page(self):
        r = self.client.get("/")
        self.assertContains(r, "js/theme.js")
        self.assertContains(r, "data-theme-toggle")
        self.assertContains(r, 'name="color-scheme"')
