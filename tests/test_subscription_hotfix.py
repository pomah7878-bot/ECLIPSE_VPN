"""Регрессионные тесты hotfix подписок Happ/INCY."""
import asyncio
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bot.utils.subscription_upstream import filter_upstream_headers  # noqa: E402
from bot.services.subscription_fetch import fetch_subscription_via_panel_api  # noqa: E402


class _FakeClient:
    async def get_subscription_link(self, sub_id):
        return "vless://one\nvless://two"


class SubscriptionHotfixTests(unittest.TestCase):
    def test_content_encoding_is_stripped(self):
        headers = list(filter_upstream_headers([
            ("Content-Encoding", "gzip"),
            ("Content-Length", "123"),
            ("Content-Type", "text/plain; charset=utf-8"),
            ("profile-title", "ECLIPSE"),
        ]))
        keys = {k.lower() for k, _ in headers}
        self.assertNotIn("content-encoding", keys)
        self.assertNotIn("content-length", keys)
        self.assertIn("content-type", keys)
        self.assertIn("profile-title", keys)

    def test_panel_api_fetch(self):
        async def fake_get_client(server_id):
            self.assertEqual(server_id, 5)
            return _FakeClient()

        body = asyncio.run(fetch_subscription_via_panel_api(
            {"server_id": 5, "sub_id": "abc"},
            "abc",
            get_client_func=fake_get_client,
        ))
        self.assertIsInstance(body, bytes)
        self.assertIn(b"vless://one", body)

    def test_panel_api_empty_returns_none(self):
        class EmptyClient:
            async def get_subscription_link(self, sub_id):
                return None

        async def fake_get_client(server_id):
            return EmptyClient()

        body = asyncio.run(fetch_subscription_via_panel_api(
            {"server_id": 5, "sub_id": "abc"},
            "abc",
            get_client_func=fake_get_client,
        ))
        self.assertIsNone(body)


if __name__ == "__main__":
    unittest.main()
