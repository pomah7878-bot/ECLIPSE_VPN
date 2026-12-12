"""Тесты CSRF-мидлвари и строгой проверки ключа приложения."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SUPPORT_API_TOKEN", "dummy")

from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from bot.webapp import server as srv


async def _ok_handler(request):
    return web.Response(text="ok")


class CsrfMiddlewareTest(unittest.IsolatedAsyncioTestCase):
    async def _call(self, method, cookie=None, origin=None, extra_headers=None):
        headers = {}
        if cookie:
            headers["Cookie"] = f"site_session={cookie}"
        if origin:
            headers["Origin"] = origin
        if extra_headers:
            headers.update(extra_headers)
        req = make_mocked_request(method, "/api/public/account/profile", headers=headers)
        with mock.patch.object(srv, "_build_cors_allowed", return_value=("https://example.com",)):
            return await srv.csrf_middleware(req, _ok_handler)

    async def test_same_origin_post_allowed(self):
        resp = await self._call("POST", cookie="abc", origin="https://example.com")
        self.assertEqual(resp.status, 200)

    async def test_foreign_origin_post_blocked(self):
        resp = await self._call("POST", cookie="abc", origin="https://evil.example")
        self.assertEqual(resp.status, 403)

    async def test_post_without_origin_blocked_for_cookie(self):
        resp = await self._call("POST", cookie="abc")
        self.assertEqual(resp.status, 403)

    async def test_post_without_origin_allowed_for_native_client(self):
        """Windows/Android/TV шлют cookie, но не шлют Origin — их не блокируем."""
        resp = await self._call(
            "POST", cookie="abc", extra_headers={"X-Eclipse-App": "1"}
        )
        self.assertEqual(resp.status, 200)

    async def test_post_without_session_cookie_allowed(self):
        """Mini App и приложение работают без cookie — их не трогаем."""
        resp = await self._call("POST", origin="https://evil.example")
        self.assertEqual(resp.status, 200)

    async def test_get_not_checked(self):
        resp = await self._call("GET", cookie="abc", origin="https://evil.example")
        self.assertEqual(resp.status, 200)


class AppTrustTest(unittest.TestCase):
    def _trusted(self, settings, headers):
        req = make_mocked_request("POST", "/api/public/trial", headers=headers)

        def fake_get_setting(key, default=None):
            return settings.get(key, default)

        with mock.patch("database.requests.get_setting", side_effect=fake_get_setting):
            return srv._is_trusted_app_request(req)

    def test_requires_header(self):
        self.assertFalse(self._trusted({"app_client_secret": "s3cret"}, {}))

    def test_distribution_mode_allows_old_builds(self):
        """После /app_secret new проверка ещё выключена — старые сборки работают."""
        self.assertTrue(self._trusted({"app_client_secret": "s3cret"}, {"X-Eclipse-App": "1"}))

    def test_correct_key_in_enforced_mode(self):
        self.assertTrue(self._trusted(
            {"app_client_secret": "s3cret", "app_client_secret_enforced": "1"},
            {"X-Eclipse-App": "1", "X-Eclipse-App-Key": "s3cret"},
        ))

    def test_wrong_key_in_enforced_mode(self):
        self.assertFalse(self._trusted(
            {"app_client_secret": "s3cret", "app_client_secret_enforced": "1"},
            {"X-Eclipse-App": "1", "X-Eclipse-App-Key": "wrong"},
        ))

    def test_missing_key_in_enforced_mode(self):
        self.assertFalse(self._trusted(
            {"app_client_secret": "s3cret", "app_client_secret_enforced": "1"},
            {"X-Eclipse-App": "1"},
        ))

    def test_no_secret_trusted_by_default(self):
        """Без секрета клиенты работают по одному заголовку — иначе ломается триал."""
        self.assertTrue(self._trusted({}, {"X-Eclipse-App": "1"}))

    def test_no_secret_can_be_locked_down(self):
        """Админ может явно запретить доверие без секрета: compat=0."""
        self.assertFalse(self._trusted(
            {"app_client_secret_compat": "0"}, {"X-Eclipse-App": "1"}
        ))


if __name__ == "__main__":
    unittest.main()
