"""Содержимое и оформление публичного лендинга приложений."""
import os
import re
import sys
import unittest
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests._temp import make_temp_dir

_tmp = make_temp_dir()
os.environ["ECLIPSE_DB_PATH"] = os.path.join(_tmp, "landing_content.db")
os.environ.setdefault("SUPPORT_API_TOKEN", "dummy")

from bot.webapp import server as sv  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WEBAPP = ROOT / "bot" / "webapp"
TEMPLATES = WEBAPP / "templates"
STATIC = WEBAPP / "static"
SITEMAP_NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _meta_content(html: str, attribute: str, key: str) -> str:
    match = re.search(
        rf'<meta[^>]*{attribute}="{re.escape(key)}"[^>]*content="([^"]*)"',
        html,
    )
    return match.group(1) if match else ""


class LandingContentTest(unittest.TestCase):
    def setUp(self):
        self.html = _read(TEMPLATES / "app_premium.html")
        self.windows_html = _read(TEMPLATES / "app_windows_premium.html")
        self.css = _read(STATIC / "app-premium.css")

    def test_landing_has_all_platforms(self):
        for section in ("apps", "windows", "tv"):
            self.assertIn(f'id="{section}"', self.html)
        for href in ("/app/phone", "/app/tv", "/app/windows"):
            self.assertIn(f'href="{href}"', self.html)

    def test_header_hero_and_final_cta_are_platform_neutral(self):
        header = self.html.split("<header", 1)[1].split("</header>", 1)[0]
        hero = self.html.split('<section class="hero">', 1)[1].split("</section>", 1)[0]
        final = self.html.split('<div class="final reveal">', 1)[1].split("</section>", 1)[0]

        self.assertIn('href="#apps"', header)
        self.assertIn("Все приложения", header)
        self.assertNotIn("/client-update/", header)

        self.assertIn('href="#apps"', hero)
        self.assertIn("Выбрать приложение", hero)
        self.assertNotIn("/client-update/", hero)

        self.assertIn('href="#apps"', final)
        self.assertIn("Выбрать приложение", final)
        self.assertNotIn("/client-update/", final)

    def test_meta_mentions_all_three_platforms(self):
        title = re.search(r"<title>(.*?)</title>", self.html)
        self.assertIsNotNone(title)
        values = {
            "title": title.group(1),
            "description": _meta_content(self.html, "name", "description"),
            "og:title": _meta_content(self.html, "property", "og:title"),
            "og:description": _meta_content(self.html, "property", "og:description"),
        }
        for name, value in values.items():
            for platform in ("Windows", "Android", "Android TV"):
                self.assertIn(platform, value, f"{name} не упоминает {platform}")

    def test_css_refs_and_theme_color_are_synced(self):
        for name in (
            "app_premium.html",
            "app_phone_premium.html",
            "app_tv_premium.html",
            "app_windows_premium.html",
        ):
            html = _read(TEMPLATES / name)
            self.assertIn('href="/static/app-premium.css?v=24"', html, name)
            self.assertIn('<meta name="theme-color" content="#05070d">', html, name)
        for name in ("app_stub.html", "app_login.html"):
            self.assertIn(
                '<meta name="theme-color" content="#05070d">',
                _read(TEMPLATES / name),
                name,
            )

    def test_premium_css_uses_unified_palette(self):
        for token in (
            "--graphite: #05070d;",
            "--navy: #0b111c;",
            "--navy-soft: #111827;",
            "--gold: #d8b45a;",
            "--champagne: #f3dc9a;",
            "--white: #f7f5ef;",
            "--muted: #a9b3c5;",
            "--dim: #6f7a8e;",
            "--line: rgba(216, 180, 90, .16);",
        ):
            self.assertIn(token, self.css)

        assets = [STATIC / "app-premium.css", STATIC / "app-pages.css"]
        assets.extend(TEMPLATES.glob("app_*.html"))
        legacy = (
            r"#080a0e",
            r"#d6ac58",
            r"#f1d59a",
            r"#0c1420",
            r"#101a29",
            r"#c39748",
            r"rgba\(\s*214\s*,\s*172\s*,\s*88",
            r"rgba\(\s*241\s*,\s*213\s*,\s*154",
            r"rgba\(\s*10\s*,\s*15\s*,\s*23",
            r"rgba\(\s*12\s*,\s*20\s*,\s*32",
            r"rgba\(\s*20\s*,\s*29\s*,\s*43",
            r"rgba\(\s*255\s*,\s*248\s*,\s*231",
        )
        for path in assets:
            text = _read(path).lower()
            for pattern in legacy:
                self.assertNotRegex(text, pattern, f"старая палитра в {path.name}")

    def test_windows_screenshots_are_fresh(self):
        for name in ("windows-home.webp", "windows-connected.webp"):
            path = STATIC / "app-preview" / name
            self.assertTrue(path.is_file(), name)
            with Image.open(path) as image:
                self.assertEqual(image.format, "WEBP", name)
                self.assertEqual(image.size, (520, 860), name)
        self.assertFalse((STATIC / "app-preview" / "windows-settings.webp").exists())

        self.assertIn("windows-connected.webp", self.windows_html)
        self.assertNotIn("windows-settings.webp", self.windows_html)
        self.assertNotIn("motion-settings", self.windows_html)
        self.assertNotIn("settings-focus", self.windows_html)
        self.assertNotIn("Kill Switch · туннель · QR", self.windows_html)
        self.assertIn("Главный экран", self.windows_html)
        self.assertIn("VPN отключён", self.windows_html)
        self.assertIn("VPN подключён", self.windows_html)
        self.assertIn("windows-home.webp?v=2", self.html)
        self.assertNotIn("windows-settings.webp", self.html)

        for name in (
            "app_premium.html",
            "app_phone_premium.html",
            "app_tv_premium.html",
            "app_windows_premium.html",
        ):
            html = _read(TEMPLATES / name)
            for src in re.findall(r'(?:src|href)="(/static/[^"?#]+\.webp)', html):
                self.assertTrue(
                    (STATIC / src.removeprefix("/static/")).is_file(),
                    f"{name}: нет файла {src}",
                )


class LandingSitemapTest(unittest.IsolatedAsyncioTestCase):
    async def test_app_pages_are_in_sitemap_with_metadata(self):
        with (
            patch("database.requests.get_effective_webapp_url", return_value="https://vpn.example"),
            patch("database.requests.is_welcome_page_enabled", return_value=False),
            patch("bot.services.server_status.is_enabled", return_value=False),
        ):
            response = await sv.handle_sitemap_xml(None)

        self.assertEqual(response.status, 200)
        root = ET.fromstring(response.text)
        entries = {}
        for url in root.findall("s:url", SITEMAP_NS):
            loc = url.findtext("s:loc", namespaces=SITEMAP_NS)
            entries[loc] = {
                "lastmod": url.findtext("s:lastmod", namespaces=SITEMAP_NS),
                "changefreq": url.findtext("s:changefreq", namespaces=SITEMAP_NS),
                "priority": url.findtext("s:priority", namespaces=SITEMAP_NS),
            }

        self.assertIn("https://vpn.example/shop", entries)
        for path in ("/app", "/app/phone", "/app/tv", "/app/windows"):
            entry = entries.get(f"https://vpn.example{path}")
            self.assertIsNotNone(entry, path)
            date.fromisoformat(entry["lastmod"])
            self.assertEqual(entry["changefreq"], "weekly")
            self.assertGreater(float(entry["priority"]), 0.5)
        self.assertNotIn("https://vpn.example/app/android", entries)


if __name__ == "__main__":
    unittest.main()
