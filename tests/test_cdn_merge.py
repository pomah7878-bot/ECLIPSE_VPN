"""CDN-ссылки в подписке: берём через API панели, а не через медленный публичный URL."""
import os
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests._temp import make_temp_dir

_tmp = make_temp_dir()
os.environ["ECLIPSE_DB_PATH"] = os.path.join(_tmp, "cdn_merge.db")
os.environ.setdefault("SUPPORT_API_TOKEN", "dummy")

from database.migrations import run_migrations  # noqa: E402

run_migrations()

from bot.services import cdn  # noqa: E402


class CdnMergeTest(unittest.TestCase):
    KEY = {"id": 7, "sub_id": "main-sub-id", "server_id": 1}

    def _active_pack(self):
        return patch.object(cdn.db_cdn, "get_pack", return_value={"status": cdn.db_cdn.STATUS_ACTIVE})

    def test_api_links_used_and_public_url_skipped(self):
        client = AsyncMock()
        client.get_subscription_link.return_value = "vless://cdn-link"
        client.build_subscription_url.side_effect = AssertionError("публичный URL не должен использоваться")
        session_factory = AsyncMock()
        with self._active_pack(), \
             patch("bot.services.vpn_api.get_client", AsyncMock(return_value=client)):
            merged = __import__("asyncio").run(
                cdn.merge_cdn_into_subscription(b"vless://main-link\n", self.KEY, {}, session_factory)
            )
        text = merged.decode("utf-8")
        self.assertIn("vless://main-link", text)
        self.assertIn("vless://cdn-link", text)
        session_factory.assert_not_called()

    def test_no_api_links_and_no_url_returns_body(self):
        client = AsyncMock()
        client.get_subscription_link.return_value = None
        client.build_subscription_url.return_value = None
        with self._active_pack(), \
             patch("bot.services.vpn_api.get_client", AsyncMock(return_value=client)):
            merged = __import__("asyncio").run(
                cdn.merge_cdn_into_subscription(b"vless://main-link\n", self.KEY, {}, AsyncMock())
            )
        self.assertEqual(merged, b"vless://main-link\n")

    def test_inactive_pack_returns_body_immediately(self):
        with patch.object(cdn.db_cdn, "get_pack", return_value={"status": "expired"}):
            merged = __import__("asyncio").run(
                cdn.merge_cdn_into_subscription(b"vless://main-link\n", self.KEY, {}, AsyncMock())
            )
        self.assertEqual(merged, b"vless://main-link\n")


if __name__ == "__main__":
    unittest.main()
