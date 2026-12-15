"""Smoke-тест после деплоя: оценка проверок, текст уведомления, проверка БД."""
import importlib.util
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_SPEC = importlib.util.spec_from_file_location("smoke_check_mod", ROOT / "scripts" / "smoke_check.py")
smoke = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(smoke)


class EvaluateSmokeTest(unittest.TestCase):
    def test_all_ok(self):
        checks = [("Сервисы", True, "ok"), ("Сайт", True, "ok")]
        ok, failures = smoke.evaluate_smoke(checks)
        self.assertTrue(ok)
        self.assertEqual(failures, [])

    def test_failures_collected(self):
        checks = [
            ("Сервисы", True, "ok"),
            ("Сайт", False, "HTTP 500"),
            ("Подключения", False, "не работают 2"),
        ]
        ok, failures = smoke.evaluate_smoke(checks)
        self.assertFalse(ok)
        self.assertEqual(failures, [("Сайт", "HTTP 500"), ("Подключения", "не работают 2")])


class FormatSmokeMessageTest(unittest.TestCase):
    def test_message_contains_failures_and_passed(self):
        checks = [
            ("Сервисы", True, "ok"),
            ("Сайт", False, "health: HTTP 500"),
            ("Каскады", True, "проверено каскадов: 1 — настройки согласованы"),
        ]
        ok, failures = smoke.evaluate_smoke(checks)
        text = smoke.format_smoke_message(checks, head="abc1234", failures=failures)
        self.assertIn("HEAD abc1234", text)
        self.assertIn("1 из 3", text)
        self.assertIn("Сайт: health: HTTP 500", text)
        self.assertIn("Остальное в порядке: Сервисы, Каскады", text)
        self.assertIn("logs/smoke.log", text)

    def test_message_limited(self):
        checks = [("Проверка", False, "x" * 5000)]
        _, failures = smoke.evaluate_smoke(checks)
        text = smoke.format_smoke_message(checks, head="", failures=failures)
        self.assertLessEqual(len(text), 3500)


class CheckDbTest(unittest.TestCase):
    def test_ok_and_broken_db(self):
        old = {k: os.environ.get(k) for k in ("ECLIPSE_DB_PATH", "BOT_DB_PATH")}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "ok.db")
                conn = sqlite3.connect(path)
                conn.execute("CREATE TABLE t (x INTEGER)")
                conn.commit()
                conn.close()
                os.environ["ECLIPSE_DB_PATH"] = path
                os.environ.pop("BOT_DB_PATH", None)
                name, ok, detail = smoke.check_db()
                self.assertEqual(name, "База")
                self.assertTrue(ok, detail)
                self.assertIn("ok", detail)

                broken = os.path.join(tmp, "broken.db")
                with open(broken, "wb") as fh:
                    fh.write(b"not a sqlite database at all")
                os.environ["ECLIPSE_DB_PATH"] = broken
                name, ok, detail = smoke.check_db()
                self.assertEqual(name, "База")
                self.assertFalse(ok)
                self.assertTrue(detail)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


class ParseArgsTest(unittest.TestCase):
    def test_flags(self):
        args = smoke.parse_args(["--no-notify", "--no-probe", "--wait", "5"])
        self.assertTrue(args.no_notify)
        self.assertTrue(args.no_probe)
        self.assertEqual(args.wait, 5.0)

    def test_defaults(self):
        args = smoke.parse_args([])
        self.assertFalse(args.no_notify)
        self.assertFalse(args.no_probe)
        self.assertGreater(args.wait, 0)


class ProbeRetryTest(unittest.TestCase):
    def test_retries_once_on_bad_result(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        from bot.services import connection_probe as cp

        bad = {"results": [{"status": "bad", "title": "X", "detail": "таймаут"}], "error": ""}
        good = {"results": [{"status": "ok", "title": "X", "detail": "ок"}], "error": ""}
        probe = AsyncMock(side_effect=[bad, good])
        with patch.object(cp, "get_key_id", return_value=22), patch.object(cp, "probe_configured", probe):
            name, ok, detail = asyncio.run(smoke.check_probe())
        self.assertEqual(name, "Подключения")
        self.assertTrue(ok, detail)
        self.assertIn("работают 1", detail)
        self.assertEqual(probe.await_count, 2)

    def test_no_retry_when_all_ok(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        from bot.services import connection_probe as cp

        good = {"results": [{"status": "ok", "title": "X", "detail": "ок"}], "error": ""}
        probe = AsyncMock(return_value=good)
        with patch.object(cp, "get_key_id", return_value=22), patch.object(cp, "probe_configured", probe):
            _, ok, _ = asyncio.run(smoke.check_probe())
        self.assertTrue(ok)
        self.assertEqual(probe.await_count, 1)

    def test_persistent_bad_fails(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        from bot.services import connection_probe as cp

        bad = {"results": [{"status": "bad", "title": "X", "detail": "таймаут"}], "error": ""}
        probe = AsyncMock(return_value=bad)
        with patch.object(cp, "get_key_id", return_value=22), patch.object(cp, "probe_configured", probe):
            _, ok, detail = asyncio.run(smoke.check_probe())
        self.assertFalse(ok)
        self.assertIn("не работают 1", detail)
        self.assertEqual(probe.await_count, 2)


if __name__ == "__main__":
    unittest.main()
