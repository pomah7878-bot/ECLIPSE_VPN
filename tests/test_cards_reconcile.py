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

    def test_stale_pending_cards_canceled(self):
        from database.connection import get_db
        from database.db_payments import cancel_stale_cards_orders
        with get_db() as conn:
            conn.execute("INSERT OR IGNORE INTO users (telegram_id, username) VALUES (999000333, 'stale_test')")
            uid = conn.execute("SELECT id FROM users WHERE telegram_id=999000333").fetchone()["id"]
            conn.execute(
                "INSERT INTO payments (user_id, order_id, payment_type, amount_cents, status, created_at) "
                "VALUES (?, '00STALE1', 'cards', 35900, 'pending', datetime('now', '-20 days'))",
                (uid,),
            )
            conn.execute(
                "INSERT INTO payments (user_id, order_id, payment_type, amount_cents, status, created_at) "
                "VALUES (?, '00FRESH1', 'cards', 35900, 'pending', datetime('now', '-1 hour'))",
                (uid,),
            )
        canceled = cancel_stale_cards_orders()
        self.assertGreaterEqual(canceled, 1)
        with get_db() as conn:
            stale = conn.execute("SELECT status FROM payments WHERE order_id='00STALE1'").fetchone()["status"]
            fresh = conn.execute("SELECT status FROM payments WHERE order_id='00FRESH1'").fetchone()["status"]
        self.assertEqual(stale, "canceled")
        self.assertEqual(fresh, "pending")

    def test_stale_non_cards_pending_canceled(self):
        from database.connection import get_db
        from database.db_payments import cancel_stale_pending_orders
        with get_db() as conn:
            conn.execute("INSERT OR IGNORE INTO users (telegram_id, username) VALUES (999000444, 'stale2')")
            uid = conn.execute("SELECT id FROM users WHERE telegram_id=999000444").fetchone()["id"]
            for oid, ptype, created in (
                ("00OLDN", None, "-10 days"),
                ("00OLDR", "yookassa_qr", "-10 days"),
                ("00FRESHS", "stars", "-1 day"),
                ("00OLDC", "cards", "-10 days"),
            ):
                conn.execute(
                    "INSERT INTO payments (user_id, order_id, payment_type, amount_cents, status, created_at) "
                    "VALUES (?, ?, ?, 100, 'pending', datetime('now', ?))",
                    (uid, oid, ptype, created),
                )
        canceled = cancel_stale_pending_orders()
        self.assertGreaterEqual(canceled, 2)
        with get_db() as conn:
            statuses = {
                r["order_id"]: r["status"]
                for r in conn.execute(
                    "SELECT order_id, status FROM payments "
                    "WHERE order_id IN ('00OLDN','00OLDR','00FRESHS','00OLDC')"
                )
            }
        self.assertEqual(statuses["00OLDN"], "canceled")
        self.assertEqual(statuses["00OLDR"], "canceled")
        self.assertEqual(statuses["00FRESHS"], "pending")
        self.assertEqual(statuses["00OLDC"], "pending")

    def test_create_pending_order_sets_created_at(self):
        from database.connection import get_db
        with get_db() as conn:
            conn.execute("INSERT OR IGNORE INTO users (telegram_id, username) VALUES (999000222, 'reconcile_test2')")
            uid = conn.execute("SELECT id FROM users WHERE telegram_id=999000222").fetchone()["id"]
        _, order_id = create_pending_order(user_id=uid, tariff_id=None, payment_type="cards", vpn_key_id=None)
        row = find_order_by_order_id(order_id)
        self.assertIsNotNone(row)
        self.assertIsNotNone(row.get("created_at"))


class CardsAiCheckTest(unittest.TestCase):
    """Проверка Telegram-платежей для AI-помощника (check_user_telegram_payments)."""

    def _run(self, pending_seq, payments, *, complete=None, existing=None, fetch_error=None):
        complete = complete or AsyncMock(return_value={"ok": True, "processed_now": True})
        fetch = AsyncMock(side_effect=fetch_error) if fetch_error else AsyncMock(return_value=payments)
        queue = list(pending_seq)

        def get_user_orders(*_args, **_kwargs):
            return queue.pop(0) if queue else []

        with patch.object(cr, "_get_pending_orders_for_user", Mock(side_effect=get_user_orders)), \
             patch.object(cr, "_fetch_succeeded_payments", fetch), \
             patch.object(cr, "_find_order_by_yookassa_id", Mock(return_value=existing)), \
             patch.object(cr, "_save_yookassa_payment_id", Mock(return_value=True)), \
             patch.object(cr, "_complete_order", complete), \
             patch.object(cr, "_notify_admins", AsyncMock()) as notify:
            result = asyncio.run(cr.check_user_telegram_payments(157197930, object(), now=NOW))
        return result, complete, notify

    def test_completed_order_reported(self):
        result, complete, _ = self._run([[_order()], []], [_payment()])
        self.assertEqual(result["completed_orders"], ["009t"])
        self.assertEqual(result["pending_after"], 0)
        self.assertEqual(result["completed"], 1)
        self.assertEqual(len(result["yookassa_payments"]), 1)
        complete.assert_awaited_once()

    def test_pending_order_with_yookassa_success_reported(self):
        result, _, _ = self._run(
            [[_order()], [_order()]],
            [_payment()],
            complete=AsyncMock(return_value={"ok": False, "text": "не завершён"}),
        )
        self.assertEqual(result["pending_after"], 1)
        self.assertEqual(result["completed"], 0)
        self.assertEqual(result["pending_orders"], ["009t"])
        self.assertEqual(len(result["yookassa_payments"]), 1)
        self.assertEqual(result["errors"], 1)

    def test_no_pending_no_payments(self):
        result, complete, _ = self._run([[]], [])
        self.assertEqual(result["pending_after"], 0)
        self.assertEqual(result["yookassa_payments"], [])
        complete.assert_not_awaited()

    def test_success_payment_without_pending_order_reported(self):
        result, complete, _ = self._run([[]], [_payment()])
        self.assertEqual(result["pending_after"], 0)
        self.assertEqual(result["completed"], 0)
        self.assertEqual(len(result["yookassa_payments"]), 1)
        complete.assert_not_awaited()

    def test_yookassa_error_reported(self):
        result, _, _ = self._run([[]], [], fetch_error=RuntimeError("ЮKassa недоступна"))
        self.assertEqual(result["yookassa_payments"], [])
        self.assertIsNotNone(result["error"])

    def test_find_telegram_payments_filters_by_user(self):
        payments = [
            _payment(pid="pay-1", desc="157197930"),
            _payment(pid="pay-2", desc="999999999", created="2026-12-14T17:52:00.000Z"),
            _payment(pid="pay-3", cms="yookassa", desc="157197930"),
        ]
        with patch.object(cr, "_fetch_succeeded_payments", AsyncMock(return_value=payments)):
            found = asyncio.run(cr.find_telegram_payments(157197930, now=NOW))
        self.assertEqual([p["id"] for p in found], ["pay-1"])
        self.assertEqual(found[0]["amount_cents"], 35900)


if __name__ == "__main__":
    unittest.main()
