"""Сверка потерянных Telegram-платежей (cards): сопоставление с ЮKassa и зачисление."""
import asyncio
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import ANY, AsyncMock, Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests._temp import make_temp_dir

_tmp = make_temp_dir()
os.environ["ECLIPSE_DB_PATH"] = os.path.join(_tmp, "cards_reconcile.db")
os.environ.setdefault("SUPPORT_API_TOKEN", "dummy")

from database.migrations import run_migrations  # noqa: E402

run_migrations()

from bot.services import cards_reconcile as cr  # noqa: E402
from database.db_payments import (  # noqa: E402
    create_pending_order,
    find_order_by_order_id,
    get_pending_cards_orders_for_reconcile,
)

TZ = timezone.utc
NOW = datetime(2026, 12, 14, 18, 10, tzinfo=TZ)


def _order(order_id="009t", created="2026-12-14 17:49:01", tg=157197930,
           amount=35900, final=None):
    return {
        "order_id": order_id,
        "created_at": created,
        "user_telegram_id": tg,
        "amount_cents": amount,
        "final_amount_cents": amount if final is None else final,
    }


def _payment(pid="pay-1", created="2026-12-14T17:53:26.471Z", value="359.00",
             desc="157197930", cms="telegram_bot_apiv3"):
    return {
        "id": pid,
        "status": "succeeded",
        "created_at": created,
        "amount": {"value": value, "currency": "RUB"},
        "description": desc,
        "metadata": {"cms_name": cms, "telegram_bot_name": "https://t.me/vless_keysvpn_bot"},
    }


class CardsReconcileTest(unittest.TestCase):
    def _run(self, orders, payments=None, *, fetch_error=None, existing=None,
             complete=None, now=NOW, **kwargs):
        fetch = AsyncMock(side_effect=fetch_error) if fetch_error else AsyncMock(return_value=payments or [])
        complete = complete or AsyncMock(return_value={"ok": True, "processed_now": True})
        with patch.object(cr, "_get_pending_orders", Mock(return_value=orders)) as get_orders, \
             patch.object(cr, "_fetch_succeeded_payments", fetch), \
             patch.object(cr, "_find_order_by_yookassa_id", Mock(return_value=existing)), \
             patch.object(cr, "_save_yookassa_payment_id", Mock(return_value=True)) as save_pid, \
             patch.object(cr, "_complete_order", complete), \
             patch.object(cr, "_notify_admins", AsyncMock()) as notify:
            summary = asyncio.run(cr.reconcile_pending_cards(object(), now=now, **kwargs))
        return summary, {"get_orders": get_orders, "fetch": fetch, "save_pid": save_pid,
                         "complete": complete, "notify": notify}

    def test_matches_and_completes(self):
        summary, mocks = self._run([_order()], [_payment()])
        self.assertEqual(summary["completed"], 1)
        self.assertEqual(summary["matched"], 1)
        mocks["save_pid"].assert_called_once_with("009t", "pay-1")
        mocks["complete"].assert_awaited_once_with("009t", ANY)
        mocks["notify"].assert_awaited_once()

    def test_amount_mismatch_not_completed(self):
        summary, mocks = self._run([_order()], [_payment(value="125.00")])
        self.assertEqual(summary["completed"], 0)
        self.assertEqual(summary["matched"], 0)
        mocks["complete"].assert_not_awaited()

    def test_payment_linked_to_other_order_skipped(self):
        summary, mocks = self._run([_order()], [_payment()], existing={"order_id": "009x"})
        self.assertEqual(summary["completed"], 0)
        mocks["complete"].assert_not_awaited()

    def test_newest_order_gets_payment(self):
        orders = [
            _order(order_id="older", created="2026-12-14 17:40:00"),
            _order(order_id="newer", created="2026-12-14 17:49:01"),
        ]
        summary, mocks = self._run(orders, [_payment()])
        self.assertEqual(summary["completed"], 1)
        mocks["complete"].assert_awaited_once_with("newer", ANY)

    def test_fetch_failure_counts_error(self):
        summary, mocks = self._run([_order()], fetch_error=RuntimeError("ЮKassa недоступна"))
        self.assertEqual(summary["errors"], 1)
        self.assertEqual(summary["completed"], 0)
        mocks["complete"].assert_not_awaited()

    def test_too_fresh_order_skipped(self):
        fresh = _order(created=(NOW - timedelta(seconds=60)).strftime("%Y-%m-%d %H:%M:%S"))
        summary, mocks = self._run([fresh], [_payment()])
        self.assertEqual(summary["queued"], 0)
        mocks["fetch"].assert_not_awaited()

    def test_payment_before_order_by_too_much_ignored(self):
        summary, _ = self._run([_order()], [_payment(created="2026-12-14T17:00:00.000Z")])
        self.assertEqual(summary["completed"], 0)

    def test_not_telegram_payment_ignored(self):
        summary, _ = self._run([_order()], [_payment(cms="yookassa")])
        self.assertEqual(summary["completed"], 0)


class CardsReconcileDbTest(unittest.TestCase):
    def test_pending_query_and_created_at(self):
        from database.connection import get_db
        with get_db() as conn:
            conn.execute("INSERT OR IGNORE INTO users (telegram_id, username) VALUES (999000111, 'reconcile_test')")
            uid = conn.execute("SELECT id FROM users WHERE telegram_id=999000111").fetchone()["id"]
            conn.execute(
                "INSERT INTO payments (user_id, tariff_id, order_id, payment_type, amount_cents, "
                "status, created_at) VALUES (?, NULL, '00ZZ1', 'cards', 35900, 'pending', datetime('now', '-300 seconds'))",
                (uid,),
            )
            conn.execute(
                "INSERT INTO payments (user_id, tariff_id, order_id, payment_type, amount_cents, "
                "status, created_at) VALUES (?, NULL, '00ZZ2', 'cards', 35900, 'pending', datetime('now', '-30 seconds'))",
                (uid,),
            )
            conn.execute(
                "INSERT INTO payments (user_id, tariff_id, order_id, payment_type, amount_cents, "
                "status, created_at) VALUES (?, NULL, '00ZZ3', 'cards', 35900, 'pending', datetime('now', '-100 hours'))",
                (uid,),
            )
        rows = get_pending_cards_orders_for_reconcile(min_age_seconds=120, max_age_seconds=72 * 3600, limit=20)
        ids = {r["order_id"] for r in rows}
        self.assertIn("00ZZ1", ids)
        self.assertNotIn("00ZZ2", ids)  # слишком свежий
        self.assertNotIn("00ZZ3", ids)  # слишком старый

    def test_create_pending_order_sets_created_at(self):
        from database.connection import get_db
        with get_db() as conn:
            conn.execute("INSERT OR IGNORE INTO users (telegram_id, username) VALUES (999000222, 'reconcile_test2')")
            uid = conn.execute("SELECT id FROM users WHERE telegram_id=999000222").fetchone()["id"]
        _, order_id = create_pending_order(user_id=uid, tariff_id=None, payment_type="cards", vpn_key_id=None)
        row = find_order_by_order_id(order_id)
        self.assertIsNotNone(row)
        self.assertIsNotNone(row.get("created_at"))


if __name__ == "__main__":
    unittest.main()
