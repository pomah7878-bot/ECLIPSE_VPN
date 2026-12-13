"""Тесты сверки панели и базы: сироты классифицируются, ключи клиентов защищены."""
import io
import json
import os
import random
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests._temp import make_temp_dir
_tmp = make_temp_dir()
os.environ["ECLIPSE_DB_PATH"] = os.path.join(_tmp, "panel.t.db")
os.environ.setdefault("SUPPORT_API_TOKEN", "dummy")

from database.connection import get_db  # noqa: E402
from database.migrations import run_migrations  # noqa: E402


class FakeClient:
    def __init__(self, inbounds):
        self._inbounds = inbounds
        self.deleted = []

    async def get_inbounds(self):
        return self._inbounds

    async def delete_client(self, inbound_id, uuid):
        self.deleted.append((inbound_id, uuid))


def _inbound(clients):
    return [{"id": 1, "settings": json.dumps({"clients": clients})}]


class PanelOrphanSyncTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        run_migrations()
        base = random.randint(700000000, 799000000)
        with get_db() as conn:
            # пользователь без ключа: его клиент на панели — «защищённый» сирота
            cur = conn.execute(
                "INSERT INTO users (telegram_id, username) VALUES (?, 'known_no_key')", (base,)
            )
            cls.user_without_key = int(cur.lastrowid)
            # пользователь с ключом: его клиент на панели сиротой не считается
            cur = conn.execute(
                "INSERT INTO users (telegram_id, username) VALUES (?, 'known_with_key')", (base + 1,)
            )
            cls.user_with_key = int(cur.lastrowid)
            conn.execute(
                "INSERT OR IGNORE INTO tariffs (id, name, duration_days, price_cents, price_stars) "
                "VALUES (1, 'Тест', 30, 100, 1)"
            )
            conn.execute(
                "INSERT INTO vpn_keys (user_id, server_id, tariff_id, expires_at, panel_email) "
                "VALUES (?, NULL, 1, '2030-01-01 00:00:00', ?)",
                (cls.user_with_key, f"user_{cls.user_with_key}"),
            )

    async def test_orphans_are_classified_and_protected(self):
        from bot.handlers.admin import users_keys_deleted as mod

        unknown_id = 999999999
        fake = FakeClient(_inbound([
            {"email": f"user_{self.user_without_key}", "id": "uuid-1"},  # пользователь есть, ключа нет
            {"email": f"user_{unknown_id}", "id": "uuid-2"},             # пользователя нет → сирота
            {"email": f"user_{self.user_with_key}", "id": "uuid-3"},     # ключ есть в базе
            {"email": "stranger", "id": "uuid-4"},                       # не наш формат
        ]))

        with patch.object(mod, "get_active_servers", return_value=[{"id": 1, "name": "S1"}]), \
             patch.object(mod, "get_client_from_server_data", return_value=fake):
            found = await mod.collect_orphaned_panel_clients()

        self.assertEqual([i["email"] for i in found["deletable"]], [f"user_{unknown_id}"])
        self.assertEqual(
            [i["email"] for i in found["protected"]], [f"user_{self.user_without_key}"]
        )
        self.assertEqual(fake.deleted, [], "предпросмотр ничего не удаляет")

    async def test_delete_touches_only_deletable_and_writes_log(self):
        from bot.handlers.admin import users_keys_deleted as mod

        unknown_id = 888888888
        fake = FakeClient(_inbound([
            {"email": f"user_{self.user_without_key}", "id": "uuid-p"},
            {"email": f"user_{unknown_id}", "id": "uuid-d"},
        ]))

        with patch.object(mod, "get_active_servers", return_value=[{"id": 1, "name": "S1"}]), \
             patch.object(mod, "get_client_from_server_data", return_value=fake):
            found = await mod.collect_orphaned_panel_clients()
            stats = await mod.delete_orphaned_panel_clients(found["deletable"])

        self.assertEqual(stats["deleted_count"], 1)
        self.assertEqual(fake.deleted, [(1, "uuid-d")], "ключ пользователя удалять нельзя")
        self.assertTrue(stats["log_path"])
        with io.open(stats["log_path"], encoding="utf-8") as handle:
            log_text = handle.read()
        self.assertIn(f"user_{unknown_id}", log_text)
        self.assertNotIn(f"user_{self.user_without_key}", log_text)
        os.remove(stats["log_path"])


if __name__ == "__main__":
    unittest.main()
