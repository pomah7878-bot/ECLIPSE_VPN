"""Сохранение сводки проверки подключений в настройках БД и восстановление после рестарта."""
import asyncio
import json
import os
import sys
import time
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests._temp import make_temp_dir

_tmp = make_temp_dir()
os.environ["ECLIPSE_DB_PATH"] = os.path.join(_tmp, "probe_persistence.db")
os.environ.setdefault("SUPPORT_API_TOKEN", "dummy")

from database.migrations import run_migrations  # noqa: E402

run_migrations()

from bot.services import connection_probe as cp  # noqa: E402
from database.db_settings import get_setting, set_setting  # noqa: E402


def _summary(**overrides):
    data = {"at": time.time(), "total": 4, "ok": 3, "warn": 0, "bad": 0, "skip": 1,
            "error": "", "key_id": 1}
    data.update(overrides)
    return data


class ProbeSummaryPersistenceTest(unittest.TestCase):
    def setUp(self):
        cp.last_summary.clear()
        cp.set_key_id(1)
        set_setting(cp.SUMMARY_SETTING, "")

    def tearDown(self):
        cp.last_summary.clear()
        set_setting(cp.SUMMARY_SETTING, "")

    def test_setting_name(self):
        self.assertEqual(cp.SUMMARY_SETTING, "probe_last_summary")

    def test_save_persists_compact_summary(self):
        cp.save_summary(_summary(error="", key_id=5))
        raw = get_setting(cp.SUMMARY_SETTING, "")
        self.assertTrue(raw)
        data = json.loads(raw)
        self.assertEqual(data["total"], 4)
        self.assertEqual(data["ok"], 3)
        self.assertEqual(data["skip"], 1)
        self.assertEqual(data["bad"], 0)
        self.assertEqual(data["key_id"], 5)
        self.assertNotIn("results", data)

    def test_restored_after_memory_reset_ok(self):
        cp.save_summary(_summary(at=time.time() - 60, total=4, ok=3, skip=1, bad=0, warn=0))
        cp.last_summary.clear()  # имитируем рестарт бота
        icon, title, detail = cp.check_connections_summary()
        self.assertEqual((icon, title), ("✅", "Подключения"))
        self.assertIn("проверено 3 из 4", detail)
        self.assertIn("не работает 0", detail)
        self.assertIn("назад", detail)

    def test_restored_bad_is_red(self):
        cp.save_summary(_summary(total=3, ok=2, skip=0, bad=1, warn=0))
        cp.last_summary.clear()
        icon, _, detail = cp.check_connections_summary()
        self.assertEqual(icon, "🔴")
        self.assertIn("не работает 1", detail)

    def test_restored_warn_is_yellow(self):
        cp.save_summary(_summary(total=3, ok=2, skip=0, bad=0, warn=1))
        cp.last_summary.clear()
        icon, _, detail = cp.check_connections_summary()
        self.assertEqual(icon, "⚠️")
        self.assertIn("не работает 0", detail)

    def test_restored_error_is_red(self):
        cp.save_summary(_summary(total=0, ok=0, skip=0, bad=0, warn=0,
                                 error="RuntimeError: панель недоступна"))
        cp.last_summary.clear()
        icon, _, detail = cp.check_connections_summary()
        self.assertEqual(icon, "🔴")
        self.assertIn("не удалось проверить: RuntimeError: панель недоступна", detail)

    def test_old_summary_without_new_fields_still_works(self):
        # Сводка старого формата: нет error/key_id — должна читаться.
        set_setting(cp.SUMMARY_SETTING, json.dumps(
            {"at": time.time(), "total": 2, "ok": 1, "warn": 1, "bad": 0, "skip": 0}))
        cp.last_summary.clear()
        icon, _, detail = cp.check_connections_summary()
        self.assertEqual(icon, "⚠️")
        self.assertIn("проверено 2 из 2", detail)
        self.assertIn("не работает 0", detail)

    def test_broken_json_ignored(self):
        set_setting(cp.SUMMARY_SETTING, "{это не JSON")
        cp.last_summary.clear()
        icon, title, detail = cp.check_connections_summary()
        self.assertEqual((icon, title, detail), ("⚪", "Подключения", "ещё не проверялись"))

    def test_broken_structure_ignored(self):
        for value in ("[]", "\"строка\"", "null", "123",
                      json.dumps({"at": "вчера", "total": 2}),
                      json.dumps({"at": time.time()}),
                      json.dumps({"total": 2}),
                      json.dumps({"at": -5, "total": 2}),
                      json.dumps({"at": "nan", "total": 2}),
                      json.dumps({"at": time.time(), "total": "много"})):
            set_setting(cp.SUMMARY_SETTING, value)
            cp.last_summary.clear()
            icon, _, detail = cp.check_connections_summary()
            self.assertEqual(icon, "⚪", f"битое значение {value!r} должно игнорироваться")
            self.assertEqual(detail, "ещё не проверялись")

    def test_empty_setting_is_not_checked(self):
        cp.last_summary.clear()
        icon, title, detail = cp.check_connections_summary()
        self.assertEqual((icon, title, detail), ("⚪", "Подключения", "ещё не проверялись"))

    def test_age_in_hours_and_days(self):
        cp.save_summary(_summary(at=time.time() - 3 * 3600 - 10))
        cp.last_summary.clear()
        _, _, detail = cp.check_connections_summary()
        self.assertIn("3 ч назад", detail)
        self.assertNotIn("мин назад", detail)

        cp.save_summary(_summary(at=time.time() - 50 * 3600 - 10))
        cp.last_summary.clear()
        _, _, detail = cp.check_connections_summary()
        self.assertIn("2 дн назад", detail)

    def test_invalid_summary_not_saved(self):
        cp.save_summary({"at": time.time()})  # нет total — не пишем
        self.assertEqual(get_setting(cp.SUMMARY_SETTING, ""), "")
        self.assertEqual(cp.last_summary, {})

    def test_probe_all_saves_summary(self):
        items = [{"name": "Немецкий вход", "protocol": "vless",
                  "protocol_label": "VLESS", "security_label": "REALITY"}]
        with patch.object(cp, "load_links", AsyncMock(return_value=items)), \
             patch.object(cp, "probe_basic", AsyncMock(
                 return_value={"status": "ok", "detail": "порт отвечает, 12 мс", "ms": 12})):
            report = asyncio.run(cp.probe_all({"id": 5}, use_xray=False))
        self.assertEqual(report["error"], "")
        self.assertEqual(report["results"][0]["status"], "ok")
        data = json.loads(get_setting(cp.SUMMARY_SETTING, "") or "{}")
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["ok"], 1)
        self.assertEqual(data["bad"], 0)
        self.assertEqual(data["key_id"], 5)
        # После «рестарта» сводка читается из БД.
        cp.last_summary.clear()
        icon, _, detail = cp.check_connections_summary()
        self.assertEqual(icon, "✅")
        self.assertIn("проверено 1 из 1", detail)

    def test_probe_all_load_error_saves_error_summary(self):
        with patch.object(cp, "load_links", AsyncMock(side_effect=RuntimeError("панель недоступна"))):
            report = asyncio.run(cp.probe_all({"id": 5}, use_xray=False))
        self.assertIn("панель недоступна", report["error"])
        cp.last_summary.clear()
        icon, _, detail = cp.check_connections_summary()
        self.assertEqual(icon, "🔴")
        self.assertIn("не удалось проверить", detail)


class RealitySniMismatchTest(unittest.TestCase):
    """Рассинхрон SNI REALITY: проб определяет фактический dest-хост и помечает warn."""

    def test_rewrite_sni_replaces_query_param(self):
        link = ("vless://uuid@panel.rus.mooo.com:10443?type=tcp&security=reality"
                "&sni=samsung.ru&fp=firefox&flow=xtls-rprx-vision&pbk=AAA&sid=BBB")
        out = cp._rewrite_sni(link, "www.amd.com")
        self.assertIsNotNone(out)
        q = cp._query(out)
        self.assertEqual(q["sni"], "www.amd.com")
        # Остальные параметры сохраняются.
        self.assertEqual(q["flow"], "xtls-rprx-vision")
        self.assertEqual(q["pbk"], "AAA")
        self.assertEqual(q["sid"], "BBB")

    def test_rewrite_sni_adds_param_when_absent(self):
        link = "vless://uuid@host:10443?type=tcp&security=reality&fp=firefox"
        out = cp._rewrite_sni(link, "www.amd.com")
        self.assertIsNotNone(out)
        self.assertEqual(cp._query(out)["sni"], "www.amd.com")

    def test_rewrite_sni_invalid_link_returns_none(self):
        self.assertIsNone(cp._rewrite_sni("не ссылка", "www.amd.com"))

    def test_order_reality_candidates_puts_www_cn_first(self):
        san = ["amd.com", "account.amd.com", "www.amd.com", "download.amd.com"]
        ordered = cp._order_reality_candidates("amd.com", san)
        self.assertEqual(ordered[0], "www.amd.com")
        self.assertEqual(ordered[1], "amd.com")
        self.assertEqual(len(ordered), len(set(ordered)))  # без дублей
        self.assertIn("account.amd.com", ordered)

    def test_order_reality_candidates_no_cn(self):
        san = ["a.example", "b.example"]
        self.assertEqual(cp._order_reality_candidates("", san), san)

    def test_order_reality_candidates_cn_not_in_san_appended(self):
        san = ["a.example", "b.example"]
        ordered = cp._order_reality_candidates("c.example", san)
        self.assertEqual(ordered, ["a.example", "b.example", "c.example"])


if __name__ == "__main__":
    unittest.main()
