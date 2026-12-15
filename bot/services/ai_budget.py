"""Бюджет токенов для запросов к AI-модели.

Чистый модуль: без сети, БД и обращения к модели — только оценка и
детерминированная «усадка» запроса под лимит. Оценка намеренно
консервативная (завышает расход на ~8–15% относительно gpt-oss), чтобы
запрос гарантированно укладывался в TPM-лимит провайдера.

Порядок урезания при превышении лимита:
1. История — удаляем самые старые сообщения, оставляя минимум последнее.
2. Необязательные инструменты — по одному в порядке ``tool_drop_order``.
   Инструменты, которых нет в этом списке, на данном шаге обязательны.
3. Секции системного промпта — по ``section_trim_order``: обрезать до
   указанной длины (``limit_chars > 0``) или удалить (``limit_chars == 0``).
   Секции из ``essential_sections`` не трогаем.
4. Последний резерв — удаляем инструменты с конца списка, кроме
   ``search_knowledge_base`` и ``check_payment_now`` (если они есть).

Если после всех шагов запрос всё ещё не влезает — возвращаем best effort
с ``over_budget=True`` (исключений не бросаем).
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

# Кириллица «дороже» латиницы: в реальных токенизаторах русский текст
# занимает больше токенов на символ. Значения подобраны консервативно
# (запас в сторону завышения), чтобы не упираться в лимит 8000 TPM.
_CYRILLIC_RE = re.compile(r"[\u0400-\u04FF]")
_CYRILLIC_CHARS_PER_TOKEN = 2.9
_OTHER_CHARS_PER_TOKEN = 3.4
_TEXT_OVERHEAD_TOKENS = 2

REQUEST_OVERHEAD_TOKENS = 16
MESSAGE_OVERHEAD_TOKENS = 4
TOOL_OVERHEAD_TOKENS = 6

# Порядок, в котором МОЖНО удалять инструменты (наименее важные первыми).
# Всё, чего здесь нет, на шаге 2 считается обязательным.
DEFAULT_TOOL_DROP_ORDER: tuple[str, ...] = (
    "github_latest_release",
    "github_search",
    "web_search",
    "toggle_auto_renewal",
    "clear_device_ips",
    "disconnect_device",
)

# Пары (ключ секции, лимит символов). limit == 0 — удалить секцию целиком.
DEFAULT_SECTION_TRIM_ORDER: tuple[tuple[str, int], ...] = (
    ("kb", 800),
    ("setup", 700),
    ("kb", 0),
    ("setup", 0),
    ("app", 0),
)

# Эти инструменты не удаляем даже на последнем шаге (best effort).
_PROTECTED_FINAL_TOOLS: tuple[str, ...] = (
    "search_knowledge_base",
    "check_payment_now",
)

_ELLIPSIS = "…"


def _estimate_text(text: str) -> int:
    """Оценка токенов для непустой строки (кириллица/2.9 + прочее/3.4 + 2)."""
    if not text:
        return 0
    cyrillic = len(_CYRILLIC_RE.findall(text))
    other = len(text) - cyrillic
    raw = cyrillic / _CYRILLIC_CHARS_PER_TOKEN + other / _OTHER_CHARS_PER_TOKEN + _TEXT_OVERHEAD_TOKENS
    return max(1, int(math.ceil(raw)))


def estimate_tokens(value: Any) -> int:
    """Консервативная оценка числа токенов для строки, dict/list или None.

    * строка: ``ceil(кириллица/2.9 + прочее/3.4 + 2)``, минимум 1;
    * dict/list: сериализуем компактным JSON (``ensure_ascii=False``) и
      оцениваем как строку;
    * пустые значения (``None``, ``""``, ``[]``, ``{}``) дают 0.
    """
    if value is None:
        return 0
    if isinstance(value, str):
        return _estimate_text(value)
    if isinstance(value, (dict, list, tuple)):
        if not value:
            return 0
        serialized = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
        return _estimate_text(serialized)
    # Неожиданные скаляры (числа, bool и т.п.) оцениваем как текст.
    return _estimate_text(str(value))


def truncate_section_text(text: str, limit_chars: int) -> str:
    """Обрезает текст секции до ``limit_chars`` по границе слова/предложения.

    Результат всегда не длиннее ``limit_chars`` и оканчивается на «…», если
    обрезка произошла. Для ``limit_chars <= 0`` возвращает пустую строку.
    """
    source = text or ""
    try:
        limit = int(limit_chars)
    except (TypeError, ValueError):
        limit = 0
    if limit <= 0:
        return ""
    if len(source) <= limit:
        return source
    # Оставляем место под «…», чтобы итоговая длина не превысила лимит.
    budget = limit - 1
    if budget <= 0:
        return _ELLIPSIS[:limit]
    head = source[:budget]
    min_sentence_pos = max(1, int(budget * 0.6))
    sentence_end = -1
    for match in re.finditer(r"[.!?…]+(?=\s|$)|\n", head):
        if match.end() <= budget:
            sentence_end = match.end()
    if sentence_end >= min_sentence_pos:
        cut = head[:sentence_end]
    else:
        space_pos = head.rfind(" ")
        if space_pos > 0 and space_pos >= max(1, int(budget * 0.4)):
            cut = head[:space_pos]
        else:
            cut = head
    cut = cut.rstrip()
    result = cut + _ELLIPSIS
    if len(result) > limit:
        result = result[:limit]
    return result


def tool_name(tool: Any) -> str:
    """Имя инструмента из схемы вида ``{"function": {"name": ...}}``."""
    if isinstance(tool, dict):
        func = tool.get("function")
        if isinstance(func, dict):
            name = func.get("name")
            if isinstance(name, str):
                return name
    return ""


def _history_content(message: Any) -> Any:
    if isinstance(message, dict):
        return message.get("content")
    return message


def _system_text(base_system: str, sections: list[list[str]]) -> str:
    return base_system + "".join(text for _, text in sections)


def _estimate_request(
    base_system: str,
    sections: list[list[str]],
    history: list[Any],
    tools: list[Any],
) -> int:
    """Суммарная оценка запроса: system + история + инструменты + оверхед."""
    total = estimate_tokens(_system_text(base_system, sections))
    for message in history:
        total += MESSAGE_OVERHEAD_TOKENS + estimate_tokens(_history_content(message))
    for tool in tools:
        total += TOOL_OVERHEAD_TOKENS + estimate_tokens(tool)
    total += REQUEST_OVERHEAD_TOKENS
    return total


def fit_request(
    *,
    base_system: str,
    optional_sections: list[tuple[str, str]] | None,
    history: list[dict],
    tools: list[dict] | None,
    max_input_tokens: int,
    essential_sections: tuple[str, ...] = ("precheck",),
    tool_drop_order: tuple[str, ...] = DEFAULT_TOOL_DROP_ORDER,
    section_trim_order: tuple[tuple[str, int], ...] = DEFAULT_SECTION_TRIM_ORDER,
) -> dict:
    """Укладывает запрос в ``max_input_tokens``, не мутируя входные данные.

    Возвращает словарь с ключами: ``full_system``, ``history``, ``tools``,
    ``dropped_sections``, ``truncated_sections``, ``dropped_tools``,
    ``estimated_tokens``, ``over_budget``. На пустых/``None`` входах не
    бросает исключений.

    ``truncated_sections`` — только секции, оставшиеся в запросе обрезанными;
    если секцию сначала обрезали, а потом удалили, она попадёт только в
    ``dropped_sections``. ``dropped_tools`` — имена удалённых инструментов в
    порядке удаления.
    """
    base = "" if base_system is None else str(base_system)
    sections: list[list[str]] = []
    for item in optional_sections or ():
        try:
            key, text = item
        except (TypeError, ValueError):
            continue
        sections.append([str(key), "" if text is None else str(text)])
    history_out: list[Any] = [] if history is None else list(history)
    tools_out: list[Any] = [] if tools is None else list(tools)
    try:
        limit = int(max_input_tokens)
    except (TypeError, ValueError):
        limit = 0

    essential = set(essential_sections or ())
    dropped_sections: list[str] = []
    truncated_sections: list[str] = []
    dropped_tools: list[str] = []

    def current_tokens() -> int:
        return _estimate_request(base, sections, history_out, tools_out)

    def fits() -> bool:
        return current_tokens() <= limit

    # 1. История: удаляем самые старые сообщения, оставляя минимум последнее.
    if not fits():
        while len(history_out) > 1 and not fits():
            history_out.pop(0)

    # 2. Необязательные инструменты — по одному в порядке tool_drop_order.
    if not fits():
        for name in tool_drop_order or ():
            while not fits():
                idx = next(
                    (i for i, tool in enumerate(tools_out) if tool_name(tool) == name),
                    None,
                )
                if idx is None:
                    break
                dropped_tools.append(tool_name(tools_out.pop(idx)))
            if fits():
                break

    # 3. Секции: обрезаем/удаляем по section_trim_order, essential не трогаем.
    if not fits():
        for raw_key, raw_limit in section_trim_order or ():
            key = str(raw_key)
            if key in essential:
                continue
            try:
                limit_chars = int(raw_limit)
            except (TypeError, ValueError):
                limit_chars = 0
            target = next((state for state in sections if state[0] == key), None)
            if target is None:
                continue
            old_text = target[1]
            new_text = "" if limit_chars <= 0 else truncate_section_text(old_text, limit_chars)
            if new_text != old_text:
                target[1] = new_text
                if limit_chars <= 0:
                    if key not in dropped_sections:
                        dropped_sections.append(key)
                    if key in truncated_sections:
                        truncated_sections.remove(key)
                elif key not in dropped_sections and key not in truncated_sections:
                    truncated_sections.append(key)
            if fits():
                break

    # 4. Последний резерв: удаляем инструменты с конца, кроме защищённых.
    if not fits():
        protected = set(_PROTECTED_FINAL_TOOLS)
        idx = len(tools_out) - 1
        while idx >= 0 and not fits():
            name = tool_name(tools_out[idx])
            if name not in protected:
                dropped_tools.append(name)
                tools_out.pop(idx)
            idx -= 1

    estimated = current_tokens()
    return {
        "full_system": _system_text(base, sections),
        "history": history_out,
        "tools": tools_out,
        "dropped_sections": dropped_sections,
        "truncated_sections": truncated_sections,
        "dropped_tools": dropped_tools,
        "estimated_tokens": estimated,
        "over_budget": estimated > limit,
    }
