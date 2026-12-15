"""Тесты бюджета токенов AI-запросов (bot/services/ai_budget.py).

Запуск: .venv\\Scripts\\python.exe -m unittest tests.test_ai_budget
"""
import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bot.services.ai_budget import (  # noqa: E402
    DEFAULT_SECTION_TRIM_ORDER,
    DEFAULT_TOOL_DROP_ORDER,
    estimate_tokens,
    fit_request,
    truncate_section_text,
)


def make_tool(name: str) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": f"Инструмент {name} для проверки бюджета токенов.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Запрос"}},
                "required": ["query"],
            },
        },
    }


MANDATORY_TOOLS = [make_tool("search_knowledge_base"), make_tool("check_payment_now")]
FULL_TOOLS = [
    make_tool("search_knowledge_base"),
    make_tool("github_latest_release"),
    make_tool("web_search"),
    make_tool("github_search"),
    make_tool("toggle_auto_renewal"),
    make_tool("clear_device_ips"),
    make_tool("disconnect_device"),
    make_tool("check_payment_now"),
]
MANDATORY_TOOL_NAMES = {"search_knowledge_base", "check_payment_now"}

BASE = "Ты AI-ассистент поддержки VPN-сервиса. Отвечай кратко и по делу."

KB_TEXT = " ".join(
    ["Инструкция из базы знаний: установите приложение и импортируйте ссылку."] * 40
)
SETUP_TEXT = " ".join(
    ["Инструкция по настройке: откройте приложение и нажмите кнопку подключения."] * 30
)
SHORT_KB_TEXT = "Короткая статья базы знаний про тарифы."
SHORT_SETUP_TEXT = "Короткая инструкция по подключению."
PRECHECK_TEXT = "\n\nАВТОМАТИЧЕСКАЯ ПРОВЕРКА ПЛАТЕЖЕЙ: платёж 359 ₽ найден."
APP_TEXT = "\n\nПравило приложения: решай вопрос в приложении, не отправляй в бота."

HISTORY = [
    {"role": "user", "content": "Старый вопрос про тарифы и оплату"},
    {"role": "assistant", "content": "Старый ответ про тарифы и оплату"},
    {"role": "user", "content": "Ещё один вопрос про подключение"},
    {"role": "assistant", "content": "Ещё один ответ про подключение"},
    {"role": "user", "content": "Текущий вопрос клиента"},
]

SECTIONS = [
    ("kb", KB_TEXT),
    ("setup", SETUP_TEXT),
    ("precheck", PRECHECK_TEXT),
]


def tool_names(tools) -> list:
    return [t["function"]["name"] for t in tools]


def estimate_for(history, tools, sections, base=BASE) -> int:
    """Оценка без урезания (заведомо большой лимит)."""
    result = fit_request(
        base_system=base,
        optional_sections=sections,
        history=history,
        tools=tools,
        max_input_tokens=10**9,
    )
    return result["estimated_tokens"]


class EstimateTokensTests(unittest.TestCase):
    def test_empty_values_are_zero(self):
        self.assertEqual(estimate_tokens(None), 0)
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_tokens([]), 0)
        self.assertEqual(estimate_tokens({}), 0)

    def test_formula_for_cyrillic_and_latin(self):
        # 6 кириллических символов: ceil(6/2.9 + 2) = ceil(4.07) = 5
        self.assertEqual(estimate_tokens("Привет"), 5)
        # 5 латинских символов: ceil(5/3.4 + 2) = ceil(3.47) = 4
        self.assertEqual(estimate_tokens("Hello"), 4)

    def test_estimate_grows_with_text(self):
        short = estimate_tokens("Привет")
        long = estimate_tokens("Привет " * 50)
        self.assertGreater(long, short)
        self.assertGreater(estimate_tokens("x" * 1000), estimate_tokens("x" * 100))

    def test_dict_and_list_estimates_from_compact_json(self):
        value = {"a": "привет", "b": ["раз", "два"]}
        serialized = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        self.assertEqual(estimate_tokens(value), estimate_tokens(serialized))
        self.assertGreater(estimate_tokens(value), 0)
        self.assertGreater(estimate_tokens([1, 2, 3]), 0)

    def test_conservative_for_russian(self):
        # Для чистой кириллицы эвристика (2.9 симв./токен) завышает расход
        # относительно измеренного gpt-oss (3.27 симв./токен).
        text = "Привет " * 100
        self.assertGreaterEqual(estimate_tokens(text), len(text) / 3.27)


class TruncateSectionTests(unittest.TestCase):
    def test_short_text_unchanged(self):
        self.assertEqual(truncate_section_text("Короткий текст", 800), "Короткий текст")
        self.assertEqual(truncate_section_text("", 800), "")
        self.assertEqual(truncate_section_text("Текст", 0), "")

    def test_limit_one_gives_ellipsis(self):
        self.assertEqual(truncate_section_text("Длинный текст", 1), "…")

    def test_word_boundary(self):
        text = " ".join(f"слово{i}" for i in range(300))
        out = truncate_section_text(text, 100)
        self.assertLessEqual(len(out), 100)
        self.assertTrue(out.endswith("…"))
        core = out[:-1]
        self.assertTrue(core)
        self.assertTrue(text.startswith(core))
        # Обрезка прошла ровно на пробеле — слово не разорвано.
        self.assertEqual(text[len(core)], " ")
        self.assertTrue(core.rsplit(" ", 1)[-1].startswith("слово"))

    def test_sentence_boundary(self):
        text = "Первое предложение. Второе предложение. " * 50
        out = truncate_section_text(text, 120)
        self.assertLessEqual(len(out), 120)
        self.assertTrue(out.endswith("…"))
        core = out[:-1]
        self.assertTrue(text.startswith(core))
        self.assertTrue(core.endswith("."))
        self.assertEqual(text[len(core)], " ")


class FitRequestTests(unittest.TestCase):
    def test_fits_without_changes(self):
        tools = FULL_TOOLS
        max_tokens = estimate_for(HISTORY, tools, SECTIONS)
        history_copy = copy.deepcopy(HISTORY)
        tools_copy = copy.deepcopy(tools)
        sections_copy = copy.deepcopy(SECTIONS)

        fit = fit_request(
            base_system=BASE,
            optional_sections=SECTIONS,
            history=HISTORY,
            tools=tools,
            max_input_tokens=max_tokens,
        )

        self.assertEqual(fit["full_system"], BASE + "".join(text for _, text in SECTIONS))
        self.assertEqual(fit["history"], HISTORY)
        self.assertEqual(fit["tools"], tools)
        self.assertEqual(fit["dropped_sections"], [])
        self.assertEqual(fit["truncated_sections"], [])
        self.assertEqual(fit["dropped_tools"], [])
        self.assertEqual(fit["estimated_tokens"], max_tokens)
        self.assertFalse(fit["over_budget"])
        # Входные данные не изменены, возвращены копии списков.
        self.assertEqual(HISTORY, history_copy)
        self.assertEqual(tools, tools_copy)
        self.assertEqual(SECTIONS, sections_copy)
        self.assertIsNot(fit["history"], HISTORY)
        self.assertIsNot(fit["tools"], tools)

    def test_history_trimmed_first(self):
        tools = FULL_TOOLS
        max_tokens = estimate_for(HISTORY, tools, SECTIONS) - 1
        fit = fit_request(
            base_system=BASE,
            optional_sections=SECTIONS,
            history=HISTORY,
            tools=tools,
            max_input_tokens=max_tokens,
        )
        # Достаточно удалить одно самое старое сообщение — остальное не трогаем.
        self.assertEqual(fit["history"], HISTORY[1:])
        self.assertEqual(fit["tools"], tools)
        self.assertEqual(fit["dropped_tools"], [])
        self.assertEqual(fit["dropped_sections"], [])
        self.assertEqual(fit["truncated_sections"], [])
        self.assertFalse(fit["over_budget"])
        self.assertLessEqual(fit["estimated_tokens"], max_tokens)

    def test_optional_tools_trimmed_after_history(self):
        state_after_history = estimate_for([HISTORY[-1]], FULL_TOOLS, SECTIONS)
        max_tokens = state_after_history - 1
        fit = fit_request(
            base_system=BASE,
            optional_sections=SECTIONS,
            history=HISTORY,
            tools=FULL_TOOLS,
            max_input_tokens=max_tokens,
        )
        self.assertEqual(fit["history"], [HISTORY[-1]])
        self.assertEqual(fit["dropped_tools"], ["github_latest_release"])
        self.assertEqual(fit["dropped_sections"], [])
        self.assertEqual(fit["truncated_sections"], [])
        self.assertFalse(fit["over_budget"])
        # Исходный порядок инструментов сохранён, обязательные на месте.
        self.assertEqual(
            tool_names(fit["tools"]),
            [n for n in tool_names(FULL_TOOLS) if n != "github_latest_release"],
        )
        self.assertTrue(MANDATORY_TOOL_NAMES.issubset(set(tool_names(fit["tools"]))))

    def test_mandatory_tools_survive_step_two(self):
        # Инструменты вне tool_drop_order обязательны на шаге 2, а web_search
        # остаётся, потому что после удаления одного github_latest_release
        # запрос уже укладывается в лимит.
        tools = [
            make_tool("search_knowledge_base"),
            make_tool("custom_mandatory"),
            make_tool("github_latest_release"),
            make_tool("web_search"),
            make_tool("check_payment_now"),
        ]
        tools_after_one_drop = [t for t in tools if t["function"]["name"] != "github_latest_release"]
        max_tokens = estimate_for([HISTORY[-1]], tools_after_one_drop, SECTIONS)
        fit = fit_request(
            base_system=BASE,
            optional_sections=SECTIONS,
            history=HISTORY,
            tools=tools,
            max_input_tokens=max_tokens,
        )
        self.assertEqual(fit["dropped_tools"], ["github_latest_release"])
        self.assertEqual(
            tool_names(fit["tools"]),
            ["search_knowledge_base", "custom_mandatory", "web_search", "check_payment_now"],
        )
        self.assertEqual(fit["dropped_sections"], [])
        self.assertEqual(fit["truncated_sections"], [])
        self.assertFalse(fit["over_budget"])

    def test_kb_section_truncated_after_tools(self):
        kb_trimmed = truncate_section_text(KB_TEXT, 800)
        self.assertLess(len(kb_trimmed), len(KB_TEXT))
        sections_trimmed = [("kb", kb_trimmed), ("setup", SETUP_TEXT), ("precheck", PRECHECK_TEXT)]
        max_tokens = estimate_for([HISTORY[-1]], MANDATORY_TOOLS, sections_trimmed)
        fit = fit_request(
            base_system=BASE,
            optional_sections=SECTIONS,
            history=[HISTORY[-1]],
            tools=MANDATORY_TOOLS,
            max_input_tokens=max_tokens,
        )
        self.assertEqual(fit["truncated_sections"], ["kb"])
        self.assertEqual(fit["dropped_sections"], [])
        self.assertEqual(fit["dropped_tools"], [])
        self.assertIn(kb_trimmed, fit["full_system"])
        self.assertIn(SETUP_TEXT, fit["full_system"])
        self.assertIn(PRECHECK_TEXT, fit["full_system"])
        self.assertNotIn(KB_TEXT, fit["full_system"])
        self.assertFalse(fit["over_budget"])
        self.assertEqual(fit["history"], [HISTORY[-1]])
        self.assertEqual(fit["tools"], MANDATORY_TOOLS)

    def test_setup_section_truncated_when_kb_is_short(self):
        setup_trimmed = truncate_section_text(SETUP_TEXT, 700)
        self.assertLess(len(setup_trimmed), len(SETUP_TEXT))
        sections_trimmed = [
            ("kb", SHORT_KB_TEXT),
            ("setup", setup_trimmed),
            ("precheck", PRECHECK_TEXT),
        ]
        sections_full = [
            ("kb", SHORT_KB_TEXT),
            ("setup", SETUP_TEXT),
            ("precheck", PRECHECK_TEXT),
        ]
        max_tokens = estimate_for([HISTORY[-1]], MANDATORY_TOOLS, sections_trimmed)
        fit = fit_request(
            base_system=BASE,
            optional_sections=sections_full,
            history=[HISTORY[-1]],
            tools=MANDATORY_TOOLS,
            max_input_tokens=max_tokens,
        )
        self.assertEqual(fit["truncated_sections"], ["setup"])
        self.assertEqual(fit["dropped_sections"], [])
        self.assertIn(SHORT_KB_TEXT, fit["full_system"])
        self.assertIn(setup_trimmed, fit["full_system"])
        self.assertIn(PRECHECK_TEXT, fit["full_system"])
        self.assertNotIn(SETUP_TEXT, fit["full_system"])
        self.assertFalse(fit["over_budget"])

    def test_kb_dropped_and_precheck_kept(self):
        sections_full = [
            ("kb", KB_TEXT),
            ("setup", SHORT_SETUP_TEXT),
            ("precheck", PRECHECK_TEXT),
            ("app", APP_TEXT),
        ]
        sections_without_kb = [
            ("setup", SHORT_SETUP_TEXT),
            ("precheck", PRECHECK_TEXT),
            ("app", APP_TEXT),
        ]
        max_tokens = estimate_for([HISTORY[-1]], MANDATORY_TOOLS, sections_without_kb) + 5
        fit = fit_request(
            base_system=BASE,
            optional_sections=sections_full,
            history=[HISTORY[-1]],
            tools=MANDATORY_TOOLS,
            max_input_tokens=max_tokens,
        )
        # Сначала kb обрезается до 800 (всё ещё не влезает), затем удаляется.
        self.assertEqual(fit["dropped_sections"], ["kb"])
        self.assertEqual(fit["truncated_sections"], [])
        self.assertIn(PRECHECK_TEXT, fit["full_system"])
        self.assertIn(SHORT_SETUP_TEXT, fit["full_system"])
        self.assertIn(APP_TEXT, fit["full_system"])
        self.assertNotIn(KB_TEXT[:120], fit["full_system"])
        self.assertFalse(fit["over_budget"])

    def test_precheck_essential_even_when_over_budget(self):
        tools = [
            make_tool("search_knowledge_base"),
            make_tool("list_devices"),
            make_tool("check_payment_now"),
        ]
        fit = fit_request(
            base_system=BASE,
            optional_sections=[("kb", KB_TEXT), ("precheck", PRECHECK_TEXT), ("app", APP_TEXT)],
            history=[HISTORY[-1]],
            tools=tools,
            max_input_tokens=1,
        )
        self.assertTrue(fit["over_budget"])
        self.assertGreater(fit["estimated_tokens"], 1)
        # Essential-секцию не обрезаем и не удаляем.
        self.assertIn(PRECHECK_TEXT, fit["full_system"])
        self.assertNotIn("precheck", fit["dropped_sections"])
        self.assertNotIn("precheck", fit["truncated_sections"])
        # Необязательные секции урезаны/удалены.
        self.assertIn("kb", fit["dropped_sections"])
        self.assertIn("app", fit["dropped_sections"])
        # Защищённые инструменты на месте, list_devices удалён на шаге 4.
        self.assertEqual(tool_names(fit["tools"]), ["search_knowledge_base", "check_payment_now"])
        self.assertEqual(fit["dropped_tools"], ["list_devices"])
        self.assertEqual(fit["history"], [HISTORY[-1]])

    def test_final_tool_removal_order_protects_payment_and_kb(self):
        tools = [
            make_tool("search_knowledge_base"),
            make_tool("alpha"),
            make_tool("beta"),
            make_tool("check_payment_now"),
            make_tool("gamma"),
        ]
        fit = fit_request(
            base_system=BASE,
            optional_sections=[],
            history=[HISTORY[-1]],
            tools=tools,
            max_input_tokens=1,
        )
        self.assertTrue(fit["over_budget"])
        # Удаляем с конца списка, защищённые не трогаем.
        self.assertEqual(fit["dropped_tools"], ["gamma", "beta", "alpha"])
        self.assertEqual(tool_names(fit["tools"]), ["search_knowledge_base", "check_payment_now"])

    def test_custom_tool_drop_order(self):
        tools = [make_tool("alpha"), make_tool("beta")]
        tools_without_beta = [make_tool("alpha")]
        max_tokens = estimate_for([HISTORY[-1]], tools_without_beta, [])
        fit = fit_request(
            base_system=BASE,
            optional_sections=[],
            history=[HISTORY[-1]],
            tools=tools,
            max_input_tokens=max_tokens,
            tool_drop_order=("beta", "alpha"),
        )
        self.assertEqual(fit["dropped_tools"], ["beta"])
        self.assertEqual(tool_names(fit["tools"]), ["alpha"])
        self.assertFalse(fit["over_budget"])

    def test_no_tools_and_empty_history(self):
        fit = fit_request(
            base_system="",
            optional_sections=None,
            history=[],
            tools=None,
            max_input_tokens=1000,
        )
        self.assertEqual(fit["full_system"], "")
        self.assertEqual(fit["history"], [])
        self.assertEqual(fit["tools"], [])
        self.assertEqual(fit["dropped_sections"], [])
        self.assertEqual(fit["truncated_sections"], [])
        self.assertEqual(fit["dropped_tools"], [])
        # Только общий оверхед запроса.
        self.assertEqual(fit["estimated_tokens"], 16)
        self.assertFalse(fit["over_budget"])

    def test_none_inputs_do_not_raise(self):
        fit = fit_request(
            base_system=None,
            optional_sections=None,
            history=None,
            tools=None,
            max_input_tokens=100,
        )
        self.assertEqual(fit["full_system"], "")
        self.assertEqual(fit["history"], [])
        self.assertEqual(fit["tools"], [])
        self.assertFalse(fit["over_budget"])

        fit_none_limit = fit_request(
            base_system=None,
            optional_sections=None,
            history=None,
            tools=[],
            max_input_tokens=None,
        )
        self.assertTrue(fit_none_limit["over_budget"])
        self.assertEqual(fit_none_limit["tools"], [])

    def test_empty_sections_and_system_do_not_raise(self):
        fit = fit_request(
            base_system=BASE,
            optional_sections=[],
            history=[],
            tools=[],
            max_input_tokens=10**6,
        )
        self.assertEqual(fit["full_system"], BASE)
        self.assertEqual(fit["dropped_sections"], [])
        self.assertFalse(fit["over_budget"])

    def test_inputs_not_mutated_when_heavy_trimming(self):
        sections = [("kb", KB_TEXT), ("precheck", PRECHECK_TEXT), ("app", APP_TEXT)]
        history = copy.deepcopy(HISTORY)
        tools = copy.deepcopy(FULL_TOOLS)
        sections_before = copy.deepcopy(sections)
        history_before = copy.deepcopy(history)
        tools_before = copy.deepcopy(tools)

        fit = fit_request(
            base_system=BASE,
            optional_sections=sections,
            history=history,
            tools=tools,
            max_input_tokens=1,
        )

        self.assertEqual(sections, sections_before)
        self.assertEqual(history, history_before)
        self.assertEqual(tools, tools_before)
        self.assertIsNot(fit["history"], history)
        self.assertIsNot(fit["tools"], tools)
        self.assertTrue(fit["over_budget"])

    def test_default_orders_match_contract(self):
        self.assertEqual(
            DEFAULT_TOOL_DROP_ORDER,
            (
                "github_latest_release",
                "github_search",
                "web_search",
                "toggle_auto_renewal",
                "clear_device_ips",
                "disconnect_device",
            ),
        )
        self.assertEqual(
            DEFAULT_SECTION_TRIM_ORDER,
            (("kb", 800), ("setup", 700), ("kb", 0), ("setup", 0), ("app", 0)),
        )

    def test_tools_without_function_name_are_kept_until_step_four(self):
        # Некорректная схема инструмента не должна ронять fit_request.
        tools = [{"type": "function"}, make_tool("check_payment_now")]
        fit = fit_request(
            base_system=BASE,
            optional_sections=[],
            history=[],
            tools=tools,
            max_input_tokens=10**6,
        )
        self.assertEqual(fit["tools"], tools)
        self.assertFalse(fit["over_budget"])


if __name__ == "__main__":
    unittest.main()
