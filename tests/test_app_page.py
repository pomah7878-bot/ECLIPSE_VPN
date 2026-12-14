"""Страница /app: заглушка «скоро», редирект на своё приложение, лендинг на главной установке."""
import asyncio
import os
import sys
import unittest
from contextlib import ExitStack
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests._temp import make_temp_dir

_tmp = make_temp_dir()
os.environ["ECLIPSE_DB_PATH"] = os.path.join(_tmp, "app_page.db")
os.environ.setdefault("SUPPORT_API_TOKEN", "dummy")

from aiohttp import web  # noqa: E402
from aiohttp.test_utils import make_mocked_request  # noqa: E402

from bot.webapp import server as sv  # noqa: E402

SITE = "https://oskmv.example"


def _call(handler):
    async def run():
        return await handler(make_mocked_request("GET", "/app"))

    return asyncio.run(run())


class AppPagePlaceholderTest(unittest.TestCase):
    def _run(self, handler, *, own="", brand="OSKMV VPN", site=SITE, main=False, bot="OSKMV_VPN_bot"):
        patches = [
            patch("database.requests.get_effective_own_app_url", return_value=own),
            patch("database.requests.get_effective_brand_name", return_value=brand),
            patch("database.requests.get_effective_webapp_url", return_value=site),
            patch("bot.services.license.is_license_server", return_value=main),
            patch("bot.utils.runtime_state.get_bot_username", return_value=bot),
        ]
        with ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            return _call(handler)

    def test_partner_without_app_gets_branded_stub(self):
        resp = self._run(sv.handle_app_page, own="", main=False)
        self.assertEqual(resp.status, 200)
        text = resp.text
        self.assertIn("OSKMV VPN", text)
        self.assertIn("скоро появится", text)
        self.assertIn("https://t.me/OSKMV_VPN_bot", text)
        self.assertIn(f"{SITE}/shop", text)
        for client in ("Happ", "INCY", "Karing"):
            self.assertIn(client, text)
        self.assertNotIn("ECLIPSE", text)
        self.assertIn("noindex", resp.headers.get("X-Robots-Tag", ""))
        self.assertEqual(resp.headers.get("Cache-Control"), "no-cache")

    def test_main_without_app_also_gets_stub(self):
        resp = self._run(sv.handle_app_page, own="", main=True)
        self.assertEqual(resp.status, 200)
        self.assertIn("скоро появится", resp.text)

    def test_partner_with_own_app_redirects(self):
        own = "https://apps.partner.example/download"
        with self.assertRaises(web.HTTPFound) as ctx:
            self._run(sv.handle_app_page, own=own, main=False)
        self.assertEqual(ctx.exception.status, 302)
        self.assertEqual(ctx.exception.location, own)

    def test_self_referential_own_app_shows_stub_instead_of_loop(self):
        resp = self._run(sv.handle_app_page, own=f"{SITE}/app", main=False)
        self.assertEqual(resp.status, 200)
        self.assertIn("скоро появится", resp.text)

    def test_main_with_own_app_serves_landing(self):
        resp = self._run(sv.handle_app_page, own="https://example.com/app", main=True)
        self.assertIsInstance(resp, web.FileResponse)
        self.assertEqual(resp.status, 200)

    def test_brand_is_escaped(self):
        resp = self._run(sv.handle_app_page, own="", brand='<b>Bad & "X"</b>')
        self.assertNotIn("<b>Bad", resp.text)
        self.assertIn("&lt;b&gt;Bad", resp.text)
        self.assertIn("&amp;", resp.text)

    def test_app_subpages_show_stub(self):
        for handler in (sv.handle_app_phone_page, sv.handle_app_windows_page, sv.handle_app_tv_page):
            resp = self._run(handler, own="", main=False)
            self.assertEqual(resp.status, 200, handler.__name__)
            self.assertIn("скоро появится", resp.text, handler.__name__)

    def test_no_bot_username_falls_back_to_site_button(self):
        resp = self._run(sv.handle_app_page, own="", bot="")
        self.assertEqual(resp.status, 200)
        self.assertIn("Перейти на сайт", resp.text)
        self.assertIn(f"{SITE}/shop", resp.text)
        self.assertNotIn("t.me/", resp.text)

    def test_login_redirects_to_app_without_configured_app(self):
        for own, main in (("", False), ("", True), ("https://apps.partner.example/download", False)):
            with self.assertRaises(web.HTTPFound) as ctx:
                self._run(sv.handle_app_login_page, own=own, main=main)
            self.assertEqual(ctx.exception.location, "/app", (own, main))

    def test_login_page_served_on_main_with_app(self):
        resp = self._run(sv.handle_app_login_page, own="https://example.com/app", main=True)
        self.assertIsInstance(resp, web.FileResponse)


if __name__ == "__main__":
    unittest.main()
