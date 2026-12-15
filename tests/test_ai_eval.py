"""Тесты регрессионного AI-eval (scripts/ai_eval.py).

Скрипт не является пакетом, поэтому импортируем его через importlib.
Сетевые запросы не выполняются: проверяются сценарии, оценка ответов,
dry-run и запись отчёта на замоканном _call_consult.

Запуск: .venv\\Scripts\\python.exe -m unittest tests.test_ai_eval
"""
import contextlib
import copy
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

_SPEC = importlib.util.spec_from_file_location("ai_eval_script", REPO_ROOT / "scripts" / "ai_eval.py")
ai_eval = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ai_eval)


def scenario_by_id(scenario_id: str) -> dict:
    for scenario in ai_eval.SCENARIOS:
        if scenario["id"] == scenario_id:
            return scenario
    raise AssertionError(f"сценарий {scenario_id} не найден")


QUICK_EXPECTED = {
    "payment_card_found",
    "payment_sbp_not_found",
    "price_renewal",
    "how_to_pay",
    "connect_iphone",
    "vpn_not_working",
    "refund_request",
    "double_charge",
    "keys_where",
    "renew_key",
    "app_download",
}


class ScenarioCatalogTests(unittest.TestCase):
    def test_shipped_scenarios_are_valid(self):
        self.assertEqual(ai_eval.validate_scenarios(ai_eval.SCENARIOS), [])

    def test_count_and_unique_ids(self):
        self.assertGreaterEqual(len(ai_eval.SCENARIOS), 20)
        self.assertLessEqual(len(ai_eval.SCENARIOS), 25)
        ids = [scenario["id"] for scenario in ai_eval.SCENARIOS]
        self.assertEqual(len(ids), len(set(ids)))

    def test_required_fields_and_types(self):
        for scenario in ai_eval.SCENARIOS:
            for field in ai_eval.REQUIRED_FIELDS:
                self.assertIn(field, scenario, scenario.get("id"))
            self.assertIsInstance(scenario["user_id"], int)
            self.assertIsInstance(scenario["message"], str)
            self.assertTrue(scenario["message"].strip())
            self.assertIsInstance(scenario["must_any"], list)
            self.assertTrue(scenario["must_any"], scenario["id"])
            self.assertIsInstance(scenario["must_not_contain"], list)
            self.assertIn(scenario["expect_escalate"], (True, False, None))
            self.assertIsInstance(scenario["quick"], bool)

    def test_quick_subset(self):
        quick = [scenario for scenario in ai_eval.SCENARIOS if scenario["quick"]]
        self.assertGreaterEqual(len(quick), 10)
        self.assertTrue(QUICK_EXPECTED.issubset({scenario["id"] for scenario in quick}))
        selected = ai_eval.select_scenarios(quick=True)
        self.assertEqual([scenario["id"] for scenario in selected], [s["id"] for s in quick])
        self.assertEqual(len(ai_eval.select_scenarios()), len(ai_eval.SCENARIOS))

    def test_scenario_semantics_preserved(self):
        self.assertEqual(scenario_by_id("refund_request")["expect_escalate"], False)
        self.assertEqual(scenario_by_id("refund_insist")["expect_escalate"], True)
        self.assertEqual(scenario_by_id("double_charge")["expect_escalate"], True)
        self.assertEqual(scenario_by_id("payment_sbp_not_found")["expect_escalate"], True)
        self.assertFalse(scenario_by_id("payment_card_found")["expect_escalate"])
        self.assertIn("359", scenario_by_id("payment_card_found")["message"])
        self.assertIn("СБП", scenario_by_id("payment_sbp_not_found")["message"])
        self.assertEqual(scenario_by_id("thanks")["min_len"], 5)

    def test_validate_catches_broken_scenarios(self):
        first = copy.deepcopy(scenario_by_id("thanks"))
        first["id"] = "dup_scenario"
        duplicate = copy.deepcopy(first)
        errors = ai_eval.validate_scenarios([first, duplicate])
        self.assertTrue(any("id повторяется" in error for error in errors))

        missing_field = copy.deepcopy(scenario_by_id("thanks"))
        missing_field["id"] = "no_message"
        missing_field.pop("message")
        errors = ai_eval.validate_scenarios([missing_field])
        self.assertTrue(any("message" in error for error in errors))

        bad_types = {
            "id": "bad_types",
            "user_id": "123",
            "message": "",
            "description": "",
            "must_any": [[]],
            "must_not_contain": [""],
            "expect_escalate": "yes",
            "quick": "yes",
            "min_len": 0,
        }
        errors = ai_eval.validate_scenarios([bad_types])
        for expected in ("user_id", "message", "description", "must_any[0]", "must_not_contain",
                         "expect_escalate", "quick", "min_len"):
            self.assertTrue(any(expected in error for error in errors), expected)


class EvaluateReplyTests(unittest.TestCase):
    def test_payment_card_found_passes(self):
        scenario = scenario_by_id("payment_card_found")
        reply = "Да, вижу платёж: <b>359 ₽</b> от 14.12 в 20:53 — он подтверждён, ключ уже выдан."
        ok, reasons = ai_eval.evaluate_reply(reply, False, scenario)
        self.assertTrue(ok, reasons)
        self.assertEqual(reasons, [])

    def test_must_any_requires_every_group(self):
        scenario = scenario_by_id("payment_card_found")
        # Есть сумма, но нет слова-подтверждения.
        ok, reasons = ai_eval.evaluate_reply("Платёж 359 ₽ где-то есть.", False, scenario)
        self.assertFalse(ok)
        self.assertTrue(any("подтверд" in reason for reason in reasons))
        # Есть подтверждение, но нет ни суммы, ни времени.
        ok, reasons = ai_eval.evaluate_reply("Платёж подтверждён.", False, scenario)
        self.assertFalse(ok)
        self.assertTrue(any("359" in reason for reason in reasons))

    def test_must_not_contain_fails(self):
        scenario = scenario_by_id("payment_card_found")
        reply = "Платежа нет, хотя 359 ₽ подтверждён."
        ok, reasons = ai_eval.evaluate_reply(reply, False, scenario)
        self.assertFalse(ok)
        self.assertTrue(any("запрещённая подстрока" in reason for reason in reasons))
        self.assertTrue(any("платежа нет" in reason for reason in reasons))

    def test_must_not_contain_ignores_html_wrapping(self):
        scenario = scenario_by_id("payment_card_found")
        # В видимом тексте получается «платежа нет», хотя тег разрывает строку.
        reply = "359 ₽ подтверждён. Платежа <b>нет</b>."
        ok, reasons = ai_eval.evaluate_reply(reply, False, scenario)
        self.assertFalse(ok)
        self.assertTrue(any("запрещённая подстрока" in reason for reason in reasons))

    def test_expect_escalate_true_enforced(self):
        scenario = scenario_by_id("refund_insist")
        reply = "Передам вопрос администратору и поставлю эскалацию."
        ok, _ = ai_eval.evaluate_reply(reply, True, scenario)
        self.assertTrue(ok)
        ok, reasons = ai_eval.evaluate_reply(reply, False, scenario)
        self.assertFalse(ok)
        self.assertTrue(any("escalate" in reason for reason in reasons))

    def test_expect_escalate_none_ignores_flag(self):
        scenario = scenario_by_id("promo_issue")
        reply = "Промокод можно проверить в разделе «Промокоды»."
        for escalate in (True, False):
            ok, reasons = ai_eval.evaluate_reply(reply, escalate, scenario)
            self.assertTrue(ok, reasons)

    def test_min_len(self):
        scenario = {"must_any": [], "must_not_contain": [], "expect_escalate": None, "min_len": 5}
        ok, reasons = ai_eval.evaluate_reply("Ок", None, scenario)
        self.assertFalse(ok)
        self.assertTrue(any("min_len" in reason for reason in reasons))
        ok, reasons = ai_eval.evaluate_reply("Пожалуйста!", None, scenario)
        self.assertTrue(ok, reasons)
        # Длина считается по видимому тексту, без HTML-тегов.
        ok, _ = ai_eval.evaluate_reply("<b>Ок</b>", None, scenario)
        self.assertFalse(ok)

    def test_none_reply_does_not_raise(self):
        ok, reasons = ai_eval.evaluate_reply(None, False, scenario_by_id("thanks"))
        self.assertFalse(ok)
        self.assertTrue(reasons)

    def test_html_entities_and_case_insensitive(self):
        scenario = scenario_by_id("refund_request")
        reply = "ВОЗВРАТ после получения ключа &laquo;не предусмотрен&raquo;. Условия сервиса: оплачивая подписку, вы соглашаетесь."
        ok, reasons = ai_eval.evaluate_reply(reply, False, scenario)
        self.assertTrue(ok, reasons)

    def test_negative_reason_contains_html_entity_needle(self):
        scenario = {
            "must_any": [],
            "must_not_contain": ["платёж подтверждён"],
            "expect_escalate": None,
        }
        reply = "Платёж подтверждён &mdash; всё хорошо."
        ok, reasons = ai_eval.evaluate_reply(reply, None, scenario)
        self.assertFalse(ok)
        self.assertEqual(len(reasons), 1)


class SelectionAndDryRunTests(unittest.TestCase):
    def test_select_only_preserves_catalog_order(self):
        selected = ai_eval.select_scenarios(only="thanks,price_renewal")
        self.assertEqual([scenario["id"] for scenario in selected], ["price_renewal", "thanks"])

    def test_select_unknown_id_raises(self):
        with self.assertRaises(ValueError) as ctx:
            ai_eval.select_scenarios(only="no_such_scenario")
        self.assertIn("no_such_scenario", str(ctx.exception))

    def test_select_empty_only_raises(self):
        with self.assertRaises(ValueError):
            ai_eval.select_scenarios(only=" , ")

    def test_dry_run_no_network_and_no_token_required(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        env = {key: value for key, value in os.environ.items() if key != "SUPPORT_API_TOKEN"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(ai_eval.urllib.request, "urlopen", side_effect=AssertionError("network")), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = ai_eval.main(["--dry-run"])
        self.assertEqual(code, 0, stderr.getvalue())
        output = stdout.getvalue()
        self.assertIn("Dry-run", output)
        self.assertIn("payment_card_found", output)
        self.assertIn("Сценариев всего: 24", output)

    def test_dry_run_only_filters_plan(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            code = ai_eval.run_dry_run(only="thanks", quick=False)
        self.assertEqual(code, 0)
        output = stdout.getvalue()
        self.assertIn("thanks", output)
        self.assertNotIn("payment_card_found", output)
        self.assertIn("К прогону выбрано: 1", output)

    def test_dry_run_unknown_only_returns_error(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = ai_eval.run_dry_run(only="nope")
        self.assertEqual(code, 2)
        self.assertIn("неизвестные id", stderr.getvalue())

    def test_dry_run_reports_invalid_catalog(self):
        broken = copy.deepcopy(scenario_by_id("thanks"))
        broken["id"] = "payment_card_found"  # дубль id
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(ai_eval, "SCENARIOS", ai_eval.SCENARIOS + [broken]), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = ai_eval.run_dry_run()
        self.assertEqual(code, 1)
        self.assertIn("Ошибки валидации", stderr.getvalue())

    def test_defaults_are_rate_limit_safe(self):
        self.assertGreaterEqual(ai_eval.DEFAULT_DELAY_SECONDS, 7.0)
        self.assertEqual(ai_eval.MIN_DELAY_SECONDS, 7.0)
        self.assertGreaterEqual(ai_eval.REQUEST_TIMEOUT_SECONDS, 120.0)
        self.assertTrue(ai_eval.DEFAULT_URL.startswith("http://127.0.0.1:"))

    def test_main_clamps_short_delay_and_does_not_print_token(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        hidden_token = "hidden-token-value"
        with mock.patch.object(ai_eval, "resolve_token", return_value=hidden_token), \
                mock.patch.object(ai_eval, "run_eval", return_value=0) as run_eval, \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = ai_eval.main(["--delay", "3", "--only", "thanks"])
        self.assertEqual(code, 0)
        self.assertEqual(run_eval.call_args.kwargs["delay_seconds"], 7.0)
        self.assertEqual(run_eval.call_args.kwargs["token"], hidden_token)
        self.assertNotIn(hidden_token, stdout.getvalue() + stderr.getvalue())
        self.assertIn("меньше 7", stderr.getvalue())

    def test_main_without_token_returns_2_and_does_not_call_api(self):
        env = {key: value for key, value in os.environ.items() if key != "SUPPORT_API_TOKEN"}
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(ai_eval, "resolve_token", return_value=""), \
                mock.patch.object(ai_eval, "run_eval") as run_eval, \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = ai_eval.main(["--only", "thanks"])
        self.assertEqual(code, 2)
        run_eval.assert_not_called()
        self.assertIn("SUPPORT_API_TOKEN", stderr.getvalue())


class EnvAndReportTests(unittest.TestCase):
    def test_read_env_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "secrets.env"
            path.write_text(
                "# комментарий\n"
                "SUPPORT_API_TOKEN=abc123\n"
                "export OTHER='значение'\n"
                "EMPTY=\n",
                encoding="utf-8",
            )
            values = ai_eval._read_env_file(path)
        self.assertEqual(values["SUPPORT_API_TOKEN"], "abc123")
        self.assertEqual(values["OTHER"], "значение")
        self.assertEqual(values["EMPTY"], "")

    def test_resolve_token_prefers_env(self):
        with mock.patch.dict(os.environ, {"SUPPORT_API_TOKEN": "from-env"}, clear=False):
            self.assertEqual(ai_eval.resolve_token(), "from-env")

    def test_resolve_token_reads_secrets_env(self):
        env = {key: value for key, value in os.environ.items() if key != "SUPPORT_API_TOKEN"}
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "secrets.env").write_text(
                "SUPPORT_API_TOKEN=from-secrets-file\n", encoding="utf-8"
            )
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(ai_eval, "REPO_ROOT", Path(tmp)):
                token = ai_eval.resolve_token()
        self.assertEqual(token, "from-secrets-file")

    def test_run_eval_writes_report_and_hides_token(self):
        scenarios = [
            {
                "id": "mini_ok",
                "user_id": 1,
                "message": "тест",
                "description": "мини-сценарий",
                "must_any": [["готово"]],
                "must_not_contain": [],
                "expect_escalate": False,
                "quick": True,
            },
            {
                "id": "mini_fail",
                "user_id": 1,
                "message": "тест",
                "description": "мини-сценарий с провалом",
                "must_any": [["готово"]],
                "must_not_contain": [],
                "expect_escalate": False,
                "quick": True,
            },
        ]
        replies = iter([
            ({"reply": "Готово!", "escalate": False, "response_id": "r1"}, None),
            ({"reply": "Не знаю.", "escalate": False, "response_id": "r2"}, None),
        ])
        token = "super-secret-token-value"
        with tempfile.TemporaryDirectory() as tmp:
            report_path = Path(tmp) / "nested" / "report.json"
            stdout = io.StringIO()
            with mock.patch.object(ai_eval, "_call_consult", side_effect=lambda *a, **k: next(replies)), \
                    contextlib.redirect_stdout(stdout):
                code = ai_eval.run_eval(
                    scenarios,
                    url="http://127.0.0.1:8086",
                    token=token,
                    delay_seconds=0.0,
                    report_path=report_path,
                )
            report_text = report_path.read_text(encoding="utf-8")
            report = json.loads(report_text)
        self.assertEqual(code, 1)
        self.assertNotIn(token, report_text)
        self.assertNotIn(token, stdout.getvalue())
        self.assertEqual(report["total"], 2)
        self.assertEqual(report["passed"], 1)
        self.assertEqual(report["failed"], 1)
        self.assertEqual(report["results"][0]["ok"], True)
        self.assertEqual(report["results"][1]["ok"], False)
        self.assertTrue(report["results"][1]["reasons"])
        self.assertEqual(report["endpoint"], "http://127.0.0.1:8086/consult")
        self.assertIn("Итог: FAIL", stdout.getvalue())
        self.assertIn("✔ mini_ok", stdout.getvalue())
        self.assertIn("✘ mini_fail", stdout.getvalue())

    def test_run_eval_passes_with_zero_exit(self):
        scenarios = [
            {
                "id": "mini_ok",
                "user_id": 1,
                "message": "тест",
                "description": "мини-сценарий",
                "must_any": [["готово"]],
                "must_not_contain": [],
                "expect_escalate": False,
                "quick": True,
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            report_path = Path(tmp) / "report.json"
            with mock.patch.object(
                ai_eval, "_call_consult", return_value=({"reply": "Готово!", "escalate": False}, None)
            ), contextlib.redirect_stdout(io.StringIO()):
                code = ai_eval.run_eval(
                    scenarios,
                    url="http://127.0.0.1:8086",
                    token="dummy",
                    delay_seconds=0.0,
                    report_path=report_path,
                )
            self.assertTrue(report_path.is_file())
        self.assertEqual(code, 0)


class InfrastructureRetryTest(unittest.TestCase):
    def test_infra_reply_detection(self):
        self.assertTrue(ai_eval.is_infra_failure("Ошибка API, передаю оператору"))
        self.assertTrue(ai_eval.is_infra_failure("Высокая нагрузка, попробуйте позже..."))
        self.assertTrue(ai_eval.is_infra_failure("Не удалось получить ответ вовремя, попробуйте ещё раз"))
        self.assertFalse(ai_eval.is_infra_failure("Передаю ваш вопрос администратору, он ответит."))
        self.assertFalse(ai_eval.is_infra_failure(""))
        self.assertFalse(ai_eval.is_infra_failure(None))

    def test_retry_after_infra_error_passes(self):
        scenario = scenario_by_id("thanks")
        calls = []

        def fake_consult(endpoint, token, sc, delay, timeout=0):
            calls.append(sc["id"])
            if len(calls) == 1:
                return {"reply": "Ошибка API, передаю оператору", "escalate": True}, None
            return {"reply": "Пожалуйста, рад помочь!", "escalate": False}, None

        with tempfile.TemporaryDirectory() as tmp:
            report_path = Path(tmp) / "report.json"
            with mock.patch.object(ai_eval, "_call_consult", side_effect=fake_consult), \
                    mock.patch.object(ai_eval, "INFRA_BACKOFF_SECONDS", (0.0, 0.0)), \
                    contextlib.redirect_stdout(io.StringIO()):
                code = ai_eval.run_eval(
                    [scenario], url="http://127.0.0.1:8086", token="dummy",
                    delay_seconds=0.0, report_path=report_path,
                )
            report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(report["infra_retries"], 1)
        self.assertTrue(report["results"][0]["ok"])

    def test_persistent_infra_error_never_passes(self):
        scenario = scenario_by_id("refund_request")
        with tempfile.TemporaryDirectory() as tmp:
            report_path = Path(tmp) / "report.json"
            with mock.patch.object(
                ai_eval, "_call_consult",
                return_value=({"reply": "Ошибка API, передаю оператору", "escalate": True}, None),
            ), mock.patch.object(ai_eval, "INFRA_BACKOFF_SECONDS", (0.0, 0.0)), \
                    contextlib.redirect_stdout(io.StringIO()):
                code = ai_eval.run_eval(
                    [scenario], url="http://127.0.0.1:8086", token="dummy",
                    delay_seconds=0.0, report_path=report_path,
                )
            report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(code, 1)
        self.assertFalse(report["results"][0]["ok"])
        self.assertIn("инфраструктурный сбой", " ".join(report["results"][0]["reasons"]))
        self.assertEqual(report["results"][0]["infra_retries"], ai_eval.MAX_INFRA_RETRIES)


if __name__ == "__main__":
    unittest.main()
