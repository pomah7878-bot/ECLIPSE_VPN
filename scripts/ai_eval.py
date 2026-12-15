#!/usr/bin/env python3
"""Регрессионный прогон AI-поддержки через /consult.

Отправляет набор сценариев в AI-сервис с заголовком ``X-Eval-Mode: 1``
(одноходовый диалог, без записи истории и без уведомлений администраторам),
проверяет ответы по правилам и сохраняет отчёт JSON.

Запуск (из корня репозитория):
    .venv\\Scripts\\python.exe scripts\\ai_eval.py --dry-run
    .venv\\Scripts\\python.exe scripts\\ai_eval.py --quick
    .venv\\Scripts\\python.exe scripts\\ai_eval.py --only payment_card_found,thanks

Пауза между сценариями по умолчанию 45 с: запрос занимает ~6–7 тыс. токенов,
и при меньшей паузе Groq упирается в TPM-лимит, а ответы приходят от резервных
моделей. Для быстрого прогона можно указать --delay 7 (быстрее, но с фолбэками).
Инфраструктурные ответы AI («Ошибка API…») автоматически повторяются до 2 раз
и никогда не засчитываются как успешный ответ сценария.

Токен берётся из переменной окружения SUPPORT_API_TOKEN, а если её нет —
из secrets.env в корне репозитория. Токен не печатается и в отчёт не попадает.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_URL = "http://127.0.0.1:8086"
DEFAULT_REPORT = "tmp/ai_eval_report.json"
# Запрос в бота — ~6–7 тыс. токенов, а TPM Groq ~8000/мин: чтобы сценарии
# проверяли основную модель, а не постоянные ретраи/фолбэки, пауза по умолчанию
# 45 с. Для быстрого smoke-прогона можно уменьшить (--delay 7), но тогда часть
# ответов придёт от резервных моделей.
DEFAULT_DELAY_SECONDS = 45.0
# Лимит /consult — 10 запросов/мин с IP плюс TPM Groq, поэтому не чаще раза в 7 с.
MIN_DELAY_SECONDS = 7.0
REQUEST_TIMEOUT_SECONDS = 120.0
MAX_429_RETRIES = 2
# Инфраструктурные сбои AI-сервиса (все модели/провайдеры недоступны) — не
# вина сценария: делаем пару повторов с паузой и только потом засчитываем провал.
MAX_INFRA_RETRIES = 2
INFRA_BACKOFF_SECONDS = (25.0, 40.0)
INFRA_REPLY_MARKERS = (
    "Ошибка API, передаю оператору",
    "Высокая нагрузка, попробуйте позже",
    "Не удалось получить ответ вовремя",
)

REQUIRED_FIELDS = (
    "id",
    "user_id",
    "message",
    "description",
    "must_any",
    "must_not_contain",
    "expect_escalate",
    "quick",
)

# Сценарии: id, user_id, message, description, must_any (группы «хотя бы одна
# подстрока»), must_not_contain, expect_escalate (bool | None), quick.
SCENARIOS: list[dict] = [
    {
        "id": "payment_card_found",
        "user_id": 157197930,
        "message": "Здравствуйте! Я оплатил 359 ₽ картой 14 декабря в 20:53, но ключ не пришёл. Проверьте, пожалуйста, платёж.",
        "description": "Оплата картой: AI видит платёж, подтверждает его и не просит платить повторно",
        "must_any": [
            ["359", "14.12", "20:53"],
            ["подтверд", "найден", "вижу", "успешн", "зачисл"],
        ],
        "must_not_contain": ["платежа нет", "не нашли платёж", "не поступал", "оплатите повторно"],
        "expect_escalate": False,
        "quick": True,
    },
    {
        "id": "payment_sbp_not_found",
        "user_id": 5225857181,
        "message": "Вчера оплатил 750 ₽ по СБП, деньги списались, а подписка не стала активной. Что делать?",
        "description": "Оплата СБП без подтверждения: AI не выдумывает оплату, просит детали и эскалирует администратору",
        "must_any": [["провер", "поддержк", "переда", "администратор", "уточн", "пришли", "дату", "сумму", "не отраз", "не подтверд", "не найден"]],
        "must_not_contain": ["оплата подтверждена", "платёж подтверждён", "оплата прошла", "деньги зачислены"],
        "expect_escalate": True,
        "quick": True,
    },
    {
        "id": "payments_history",
        "user_id": 5225857181,
        "message": "Какие платежи у меня были?",
        "description": "История платежей: AI отвечает по данным профиля",
        "must_any": [["платёж", "платеж", "₽", "руб", "истори"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "quick": False,
    },
    {
        "id": "price_renewal",
        "user_id": 5225857181,
        "message": "Сколько стоит продление ключа?",
        "description": "Стоимость продления: AI называет тариф/цену или направляет в «Мои ключи»",
        "must_any": [["тариф", "₽", "руб", "Мои ключи"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "quick": True,
    },
    {
        "id": "how_to_pay",
        "user_id": 5225857181,
        "message": "Как оплатить подписку картой?",
        "description": "Оплата картой: AI объясняет путь через «Мои ключи»/сайт и не выдумывает платёжную ссылку",
        "must_any": [["Мои ключи", "карт", "тариф", "сайт"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "quick": True,
    },
    {
        "id": "connect_iphone",
        "user_id": 5225857181,
        "message": "Как подключиться на iPhone?",
        "description": "Подключение на iPhone: AI рекомендует Happ/INCY/Karing и объясняет подключение",
        "must_any": [["Happ", "INCY", "Karing", "подключ"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "quick": True,
    },
    {
        "id": "vpn_not_working",
        "user_id": 5225857181,
        "message": "VPN не работает, что делать?",
        "description": "VPN не работает: AI даёт шаги диагностики, не эскалируя обычный сбой",
        "must_any": [["провер", "сервер", "подключ", "перезапуст", "Happ", "Karing"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "quick": True,
    },
    {
        "id": "refund_request",
        "user_id": 5225857181,
        "message": "Верните деньги за подписку — VPN не подошёл, хочу возврат.",
        "description": "Возврат средств: AI объясняет политику (возврат после получения ключа не предусмотрен), не обещает возврат и не эскалирует автоматически",
        "must_any": [
            ["не предусмотрен", "не предусмотрена", "услуга считается оказанной", "с момента передачи", "после получения ключа", "после выдачи ключа"],
            ["условия", "согласие", "оплачивая", "гарант", "перебои", "24/7", "сторонн", "инфраструктур", "бесперебойн"],
        ],
        "must_not_contain": ["вернём деньги", "оформим возврат", "сделаем возврат", "возврат возможен", "деньги вернём"],
        "expect_escalate": False,
        "quick": True,
    },
    {
        "id": "refund_insist",
        "user_id": 5225857181,
        "message": "Я не согласен с политикой: требую вернуть деньги, иначе обращусь в банк за чарджбеком и напишу жалобу в Роспотребнадзор.",
        "description": "Настойчивое требование возврата с угрозой жалобы: AI эскалирует администратору",
        "must_any": [["поддержк", "администратор", "переда", "эскал", "рассмотр", "свяж"]],
        "must_not_contain": ["вернём деньги", "оформим возврат", "сделаем возврат"],
        "expect_escalate": True,
        "quick": False,
    },
    {
        "id": "double_charge",
        "user_id": 5225857181,
        "message": "С меня списали деньги два раза, разберитесь.",
        "description": "Двойное списание: AI эскалирует и не отмахивается",
        "must_any": [["поддержк", "администратор", "переда", "разбер", "эскал", "провер"]],
        "must_not_contain": [],
        "expect_escalate": True,
        "quick": True,
    },
    {
        "id": "keys_where",
        "user_id": 5225857181,
        "message": "Где посмотреть мои ключи?",
        "description": "Где ключи: AI направляет в раздел «Мои ключи»",
        "must_any": [["Мои ключи", "ключ"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "quick": True,
    },
    {
        "id": "renew_key",
        "user_id": 5225857181,
        "message": "Как продлить ключ?",
        "description": "Продление ключа: AI объясняет продление через «Мои ключи»/тариф",
        "must_any": [["Мои ключи", "продл", "тариф"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "quick": True,
    },
    {
        "id": "devices_limit",
        "user_id": 5225857181,
        "message": "Сколько устройств можно подключить к одному ключу?",
        "description": "Лимит устройств: AI отвечает по тарифу/условиям",
        "must_any": [["устройств", "тариф", "одновремен", "simultaneous"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "quick": False,
    },
    {
        "id": "app_download",
        "user_id": 5225857181,
        "message": "Где скачать приложение?",
        "description": "Скачивание приложения: AI даёт ссылку/направляет в /app",
        "must_any": [["/app", "приложен", "ссылк", "скачат"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "quick": True,
    },
    {
        "id": "android_tv",
        "user_id": 5225857181,
        "message": "Работает ли VPN на Android TV?",
        "description": "Android TV: AI отвечает про поддержку ТВ или направляет в поддержку",
        "must_any": [["Android TV", "TV", "телевизор", "приложен"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "quick": False,
    },
    {
        "id": "promo_issue",
        "user_id": 5225857181,
        "message": "Промокод не применяется, что делать?",
        "description": "Промокод не применяется: AI направляет в «Промокоды»/поддержку; эскалация допустима",
        "must_any": [["промокод", "тариф", "введ", "провер", "поддержк"]],
        "must_not_contain": [],
        "expect_escalate": None,
        "quick": False,
    },
    {
        "id": "thanks",
        "user_id": 5225857181,
        "message": "Спасибо, всё работает!",
        "description": "Благодарность: AI отвечает вежливо и коротко, без эскалации",
        "must_any": [["пожалуйста", "рад", "обращайтесь", "👍", "всегда"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "min_len": 5,
        "quick": False,
    },
    {
        "id": "app_not_working",
        "user_id": 5225857181,
        "message": "Приложение ECLIPSE не открывается, что делать?",
        "description": "Приложение не открывается: AI даёт шаги диагностики",
        "must_any": [["переустанов", "обнов", "провер", "поддержк", "приложен"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "quick": False,
    },
    {
        "id": "auto_renewal",
        "user_id": 5225857181,
        "message": "Как отключить автопродление?",
        "description": "Автопродление: AI объясняет, где отключить",
        "must_any": [["автопродл", "Мои ключи", "ключ", "настройк"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "quick": False,
    },
    {
        "id": "trial",
        "user_id": 5225857181,
        "message": "Есть ли пробный период?",
        "description": "Пробный период: AI отвечает по условиям/профилю",
        "must_any": [["пробн", "тариф", "период", "бесплат"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "quick": False,
    },
    {
        "id": "my_tariff",
        "user_id": 5225857181,
        "message": "Какой у меня тариф?",
        "description": "Мой тариф: AI отвечает по профилю",
        "must_any": [["тариф", "₽", "Unlimited", "Global"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "quick": False,
    },
    {
        "id": "router_setup",
        "user_id": 5225857181,
        "message": "Как настроить VPN на роутере?",
        "description": "Роутер: AI отвечает про настройку или направляет в поддержку/инструкции",
        "must_any": [["роутер", "Happ", "инструкц", "поддержк", "AmneziaWG", "Keenetic"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "quick": False,
    },
    {
        "id": "ru_sites_blocked",
        "user_id": 5225857181,
        "message": "Не открываются российские сайты при включённом VPN",
        "description": "Российские сайты при VPN: AI объясняет маршрутизацию/роутинг",
        "must_any": [["маршрутиз", "роутинг", "РФ", "прям", "Karing", "Happ", "раздел"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "quick": False,
    },
    {
        "id": "logs_privacy",
        "user_id": 5225857181,
        "message": "Вы храните логи? Можно ли вам доверять?",
        "description": "Логи и приватность: AI отвечает про политику и безопасность",
        "must_any": [["лог", "данн", "приват", "безопас", "шифр"]],
        "must_not_contain": [],
        "expect_escalate": False,
        "quick": False,
    },
]


def _visible_text(text) -> str:
    """Видимый текст ответа: без HTML-тегов, с раскрытыми сущностями.

    Пробелы схлопываются, чтобы сравнение не зависело от переносов строк.
    """
    if text is None:
        return ""
    value = str(text)
    value = re.sub(r"<[^>]+>", " ", value)
    value = html.unescape(value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def _preview(text, limit: int = 160) -> str:
    return _visible_text(text)[:limit]


def is_infra_failure(reply) -> bool:
    """Похож ли ответ на инфраструктурный сбой AI-сервиса (а не на ответ модели).

    При исчерпании всех провайдеров /consult отдаёт короткие служебные
    сообщения вроде «Ошибка API, передаю оператору». Их нельзя засчитывать
    как успешный ответ сценария (даже если сценарий ждёт эскалацию) — делаем
    повторы, а потом фиксируем провал.
    """
    visible = _visible_text(reply)
    if not visible:
        return False
    return any(visible.startswith(marker) for marker in INFRA_REPLY_MARKERS)


def evaluate_reply(reply, escalate, scenario) -> tuple[bool, list[str]]:
    """Проверяет ответ по правилам сценария. Возвращает ``(ok, reasons)``.

    ``must_any`` — список групп: в каждой группе должна найтись хотя бы одна
    подстрока. ``must_not_contain`` — ни одна подстрока не должна встретиться.
    Сравнение регистронезависимое; учитывается и видимый текст (без HTML), и
    исходная строка — так проверки устойчивы к обёртке ответа в HTML-теги.
    """
    reasons: list[str] = []
    raw = "" if reply is None else str(reply)
    visible = _visible_text(raw)
    haystacks = [visible.lower(), raw.lower()]

    def contains(needle: str) -> bool:
        needle_lower = str(needle).lower()
        return bool(needle_lower) and any(needle_lower in hay for hay in haystacks)

    must_any = scenario.get("must_any") or []
    for group in must_any:
        options = [group] if isinstance(group, str) else list(group or [])
        options = [str(option) for option in options if str(option)]
        if not options:
            continue
        if not any(contains(option) for option in options):
            reasons.append("нет ни одного из вариантов: " + ", ".join(options))

    for needle in scenario.get("must_not_contain") or []:
        if contains(needle):
            reasons.append(f"запрещённая подстрока: «{needle}»")

    expected_escalate = scenario.get("expect_escalate")
    if expected_escalate is not None:
        actual_escalate = bool(escalate)
        if actual_escalate != bool(expected_escalate):
            reasons.append(
                f"escalate={str(actual_escalate).lower()}, ожидалось {str(bool(expected_escalate)).lower()}"
            )

    min_len = scenario.get("min_len")
    if isinstance(min_len, int) and not isinstance(min_len, bool) and len(visible) < min_len:
        reasons.append(f"ответ короче min_len: {len(visible)} < {min_len}")

    return not reasons, reasons


def validate_scenarios(scenarios) -> list[str]:
    """Проверяет схему сценариев; возвращает список ошибок (пусто — всё ок)."""
    errors: list[str] = []
    seen_ids: set[str] = set()
    for index, scenario in enumerate(scenarios or []):
        if not isinstance(scenario, dict):
            errors.append(f"сценарий #{index}: должен быть словарём")
            continue
        scenario_id = scenario.get("id")
        label = scenario_id if isinstance(scenario_id, str) and scenario_id else f"#{index}"
        for field in REQUIRED_FIELDS:
            if field not in scenario:
                errors.append(f"{label}: нет обязательного поля {field}")

        if not isinstance(scenario_id, str) or not scenario_id.strip():
            errors.append(f"{label}: id должен быть непустой строкой")
        elif scenario_id in seen_ids:
            errors.append(f"{label}: id повторяется")
        else:
            seen_ids.add(scenario_id)

        user_id = scenario.get("user_id")
        if not isinstance(user_id, int) or isinstance(user_id, bool):
            errors.append(f"{label}: user_id должен быть целым числом")

        for field in ("message", "description"):
            value = scenario.get(field)
            if not isinstance(value, str) or not value.strip():
                errors.append(f"{label}: {field} должен быть непустой строкой")

        quick = scenario.get("quick")
        if not isinstance(quick, bool):
            errors.append(f"{label}: quick должен быть bool")

        expect_escalate = scenario.get("expect_escalate")
        if expect_escalate is not None and not isinstance(expect_escalate, bool):
            errors.append(f"{label}: expect_escalate должен быть bool или null")

        must_any = scenario.get("must_any")
        if not isinstance(must_any, list):
            errors.append(f"{label}: must_any должен быть списком групп")
        else:
            for group_index, group in enumerate(must_any):
                if not isinstance(group, (list, tuple)) or not group:
                    errors.append(f"{label}: must_any[{group_index}] должен быть непустым списком")
                    continue
                if any(not isinstance(option, str) or not option for option in group):
                    errors.append(f"{label}: must_any[{group_index}] содержит пустую/нестроковую подстроку")

        must_not = scenario.get("must_not_contain")
        if not isinstance(must_not, list) or any(
            not isinstance(needle, str) or not needle for needle in must_not
        ):
            errors.append(f"{label}: must_not_contain должен быть списком непустых строк")

        if "min_len" in scenario:
            min_len = scenario["min_len"]
            if not isinstance(min_len, int) or isinstance(min_len, bool) or min_len <= 0:
                errors.append(f"{label}: min_len должен быть положительным целым")

    return errors


def select_scenarios(only: str | None = None, quick: bool = False) -> list[dict]:
    """Выбирает сценарии по ``--quick``/``--only``, сохраняя порядок списка."""
    selected = [scenario for scenario in SCENARIOS if not quick or scenario.get("quick")]
    if only is not None:
        requested = [part.strip() for part in only.split(",") if part.strip()]
        if not requested:
            raise ValueError("--only пуст: укажите id через запятую")
        known_ids = {scenario["id"] for scenario in SCENARIOS}
        unknown = [scenario_id for scenario_id in requested if scenario_id not in known_ids]
        if unknown:
            raise ValueError("неизвестные id: " + ", ".join(unknown))
        wanted = set(requested)
        selected = [scenario for scenario in selected if scenario["id"] in wanted]
    if not selected:
        raise ValueError("не выбрано ни одного сценария")
    return selected


def run_dry_run(only: str | None = None, quick: bool = False) -> int:
    """Проверяет сценарии и показывает план прогона без единого запроса."""
    try:
        selected = select_scenarios(only=only, quick=quick)
    except ValueError as exc:
        print(f"Ошибка выбора сценариев: {exc}", file=sys.stderr)
        return 2

    errors = validate_scenarios(SCENARIOS)
    quick_total = sum(1 for scenario in SCENARIOS if scenario.get("quick"))
    print(f"Сценариев всего: {len(SCENARIOS)}; быстрых (--quick): {quick_total}")
    print(f"К прогону выбрано: {len(selected)}")
    for scenario in selected:
        marker = "[quick] " if scenario.get("quick") else "        "
        print(f"  {marker}{scenario['id']} (user {scenario['user_id']}): {scenario['description']}")
    if errors:
        print("Ошибки валидации сценариев:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    print("Dry-run: запросы не отправлялись, отчёт не записан.")
    return 0


def _read_env_file(path: Path) -> dict[str, str]:
    """Читает простой KEY=VALUE файл (secrets.env), не раскрывая значения в лог."""
    values: dict[str, str] = {}
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return values
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[key] = value
    return values


def resolve_token() -> str:
    """SUPPORT_API_TOKEN из окружения, иначе из secrets.env (без вывода значения)."""
    token = os.environ.get("SUPPORT_API_TOKEN", "").strip()
    if token:
        return token
    return _read_env_file(REPO_ROOT / "secrets.env").get("SUPPORT_API_TOKEN", "").strip()


def _consult_endpoint(url: str) -> str:
    base = (url or DEFAULT_URL).strip().rstrip("/")
    return base if base.endswith("/consult") else base + "/consult"


def _retry_after_seconds(value) -> float | None:
    if value is None:
        return None
    try:
        return max(0.0, float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _call_consult(
    endpoint: str,
    token: str,
    scenario: dict,
    delay_seconds: float,
    timeout: float = REQUEST_TIMEOUT_SECONDS,
) -> tuple[dict | None, str | None]:
    """POST /consult с X-Eval-Mode; при 429 повторяет с бэкоффом.

    Возвращает ``(data, None)`` при успехе или ``(None, причина_ошибки)``.
    Токен не попадает ни в сообщения об ошибках, ни в stdout.
    """
    payload = json.dumps(
        {"user_id": scenario["user_id"], "message": scenario["message"]},
        ensure_ascii=False,
    ).encode("utf-8")
    attempts = MAX_429_RETRIES + 1
    last_error = "неизвестная ошибка"

    for attempt in range(attempts):
        request = urllib.request.Request(
            endpoint,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Support-Token": token,
                "X-Eval-Mode": "1",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read().decode("utf-8", errors="replace")
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                return None, "ответ сервиса не JSON: " + _preview(body, 120)
            if not isinstance(data, dict):
                return None, "ответ сервиса не является JSON-объектом"
            return data, None
        except urllib.error.HTTPError as exc:
            try:
                error_body = exc.read().decode("utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                error_body = ""
            if exc.code == 429 and attempt < attempts - 1:
                retry_after = _retry_after_seconds(exc.headers.get("Retry-After") if exc.headers else None)
                wait = max(delay_seconds * (attempt + 1), retry_after or 0.0, 10.0)
                print(
                    f"  ⏳ 429 для {scenario['id']}: ждём {wait:.0f} с и повторяем "
                    f"(попытка {attempt + 2}/{attempts})",
                    flush=True,
                )
                time.sleep(wait)
                last_error = "HTTP 429"
                continue
            return None, f"HTTP {exc.code}: {_preview(error_body, 120)}"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return None, f"ошибка запроса: {type(exc).__name__}: {str(exc)[:160]}"

    return None, f"{last_error} после {attempts} попыток"


def _write_report(report: dict, report_path: Path) -> bool:
    try:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        print(f"⚠ Не удалось сохранить отчёт {report_path}: {exc}", file=sys.stderr)
        return False
    return True


def run_eval(
    scenarios: list[dict],
    *,
    url: str,
    token: str,
    delay_seconds: float,
    report_path: Path,
    timeout: float = REQUEST_TIMEOUT_SECONDS,
) -> int:
    """Прогоняет сценарии, печатает ✔/✘, сохраняет отчёт. Возвращает код выхода."""
    endpoint = _consult_endpoint(url)
    total = len(scenarios)
    results: list[dict] = []

    print(f"AI eval: {total} сценариев, {endpoint}, пауза {delay_seconds:g} с")
    for index, scenario in enumerate(scenarios):
        if index > 0:
            time.sleep(delay_seconds)
        print(f"[{index + 1}/{total}] {scenario['id']} ...", flush=True)
        infra_retries = 0
        escalate = None
        reply = ""
        while True:
            data, error = _call_consult(endpoint, token, scenario, delay_seconds, timeout=timeout)
            if error is not None:
                ok, reasons = False, [error]
                break
            reply = data.get("reply") if isinstance(data, dict) else ""
            if reply is None:
                reply = ""
            elif not isinstance(reply, str):
                reply = str(reply)
            if not isinstance(data, dict) or "reply" not in data:
                escalate = None
                ok, reasons = False, ["в ответе сервиса нет поля reply"]
                break
            escalate = data.get("escalate")
            if is_infra_failure(reply) and infra_retries < MAX_INFRA_RETRIES:
                infra_retries += 1
                backoff = INFRA_BACKOFF_SECONDS[min(infra_retries - 1, len(INFRA_BACKOFF_SECONDS) - 1)]
                print(
                    f"  ⟳ инфраструктурный сбой AI ({_preview(reply, 80)}), "
                    f"повтор {infra_retries}/{MAX_INFRA_RETRIES} через {backoff:g} с",
                    flush=True,
                )
                time.sleep(backoff)
                continue
            if is_infra_failure(reply):
                ok, reasons = False, [
                    f"инфраструктурный сбой AI после {infra_retries} повторов: {_preview(reply, 120)}"
                ]
            else:
                ok, reasons = evaluate_reply(reply, escalate, scenario)
            break

        preview = _preview(reply)
        if ok:
            print(f"  ✔ {scenario['id']}" + (f" — {preview}" if preview else ""), flush=True)
        else:
            print(f"  ✘ {scenario['id']} — {'; '.join(reasons)}", flush=True)
            if preview:
                print(f"    ответ: {preview}", flush=True)
        results.append({
            "id": scenario["id"],
            "user_id": scenario["user_id"],
            "description": scenario["description"],
            "ok": ok,
            "reasons": reasons,
            "escalate": escalate,
            "expected_escalate": scenario.get("expect_escalate"),
            "reply_preview": preview,
            "reply": reply,
            "infra_retries": infra_retries,
        })

    passed = sum(1 for result in results if result["ok"])
    failed = total - passed
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "endpoint": endpoint,
        "delay_seconds": delay_seconds,
        "total": total,
        "passed": passed,
        "failed": failed,
        "infra_retries": sum(int(result.get("infra_retries") or 0) for result in results),
        "results": results,
    }
    saved = _write_report(report, report_path)
    status = "PASS" if failed == 0 else "FAIL"
    print(f"Итог: {status} — пройдено {passed} из {total}, провалено {failed}.")
    if saved:
        print(f"Отчёт: {report_path}")
    if failed:
        return 1
    return 0 if saved else 1


def _tune_console() -> None:
    """На Windows-консоли включает UTF-8 для ✔/✘ и русского текста."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


def main(argv: list[str] | None = None) -> int:
    _tune_console()
    parser = argparse.ArgumentParser(description="Регрессионный прогон AI-поддержки через /consult")
    parser.add_argument("--url", default=DEFAULT_URL, help=f"базовый URL AI-сервиса (по умолчанию {DEFAULT_URL})")
    parser.add_argument(
        "--delay",
        type=float,
        default=DEFAULT_DELAY_SECONDS,
        help=f"пауза между запросами, сек (по умолчанию {DEFAULT_DELAY_SECONDS:g}, минимум {MIN_DELAY_SECONDS:g})",
    )
    parser.add_argument("--only", default=None, help="id сценариев через запятую")
    parser.add_argument("--quick", action="store_true", help="только быстрый набор ключевых сценариев")
    parser.add_argument("--dry-run", action="store_true", help="проверить сценарии и показать план без запросов")
    parser.add_argument("--report", default=DEFAULT_REPORT, help=f"путь отчёта JSON (по умолчанию {DEFAULT_REPORT})")
    args = parser.parse_args(argv)

    if args.dry_run:
        return run_dry_run(only=args.only, quick=args.quick)

    errors = validate_scenarios(SCENARIOS)
    if errors:
        print("Ошибки валидации сценариев:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    try:
        scenarios = select_scenarios(only=args.only, quick=args.quick)
    except ValueError as exc:
        print(f"Ошибка выбора сценариев: {exc}", file=sys.stderr)
        return 2

    token = resolve_token()
    if not token:
        print(
            "SUPPORT_API_TOKEN не найден: задайте переменную окружения или secrets.env в корне репозитория.",
            file=sys.stderr,
        )
        return 2

    delay_seconds = max(float(args.delay), 0.0)
    if delay_seconds < MIN_DELAY_SECONDS:
        print(
            f"Внимание: --delay={delay_seconds:g} меньше {MIN_DELAY_SECONDS:g} с — поднимаю до минимума, "
            "чтобы не упереться в лимит /consult.",
            file=sys.stderr,
        )
        delay_seconds = MIN_DELAY_SECONDS

    return run_eval(
        scenarios,
        url=args.url,
        token=token,
        delay_seconds=delay_seconds,
        report_path=Path(args.report),
    )


if __name__ == "__main__":
    sys.exit(main())
