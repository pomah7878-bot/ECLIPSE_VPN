"""Штрихкоды и коды маркировки: EAN-13, GTIN, GS1 DataMatrix.

Проверка не «исправляет» ввод молча: неверная контрольная цифра и
недопустимые символы возвращаются как ошибка, чтобы на этикетку не
попал нечитаемый код.
"""
from __future__ import annotations

import re

__all__ = [
    "ean13_check_digit",
    "normalize_ean13",
    "parse_gs1",
    "build_human_readable",
]

_DIGITS_RE = re.compile(r"\D")
# Знак группы (GS, ASCII 29) разделяет переменные поля GS1.
_GS = "\x1d"


def _digits(value: str) -> str:
    return _DIGITS_RE.sub("", value or "")


def ean13_check_digit(first12: str) -> int:
    """Контрольная цифра EAN-13 для первых 12 цифр."""
    digits = _digits(first12)[:12]
    if len(digits) != 12:
        raise ValueError("Для контрольной цифры нужно ровно 12 цифр.")
    total = 0
    for index, char in enumerate(digits):
        total += int(char) * (1 if index % 2 == 0 else 3)
    return (10 - total % 10) % 10


def normalize_ean13(value: str, *, complete: bool = False) -> dict:
    """Проверяет EAN-13.

    complete=True — 12 цифр дополняются контрольной цифрой (явное
    намерение, а не молчаливое исправление). Пробелы по краям
    отбрасываются, пробелы и буквы внутри — ошибка формата.
    """
    raw = str(value or "").strip()
    if not raw:
        return {"valid": False, "digits": "", "length": 0,
                "error": "Введите штрихкод.", "completed": False}

    if any(ch not in "0123456789" for ch in raw):
        return {"valid": False, "digits": _digits(raw), "length": len(_digits(raw)),
                "error": "Штрихкод содержит недопустимые символы: нужны только цифры.",
                "completed": False}

    digits = raw
    if len(digits) == 12:
        if not complete:
            return {"valid": False, "digits": digits, "length": 12,
                    "error": "Нужно 13 цифр: последняя — контрольная.",
                    "completed": False}
        check = ean13_check_digit(digits)
        return {"valid": True, "digits": f"{digits}{check}", "length": 13,
                "error": "", "completed": True}

    if len(digits) == 13:
        expected = ean13_check_digit(digits[:12])
        if expected != int(digits[12]):
            return {"valid": False, "digits": digits, "length": 13,
                    "error": f"Неверная контрольная цифра: должна быть {expected}.",
                    "completed": False}
        return {"valid": True, "digits": digits, "length": 13,
                "error": "", "completed": False}

    return {"valid": False, "digits": digits, "length": len(digits),
            "error": "EAN-13 — ровно 13 цифр.", "completed": False}


def parse_gs1(code: str) -> dict | None:
    """Разбирает GS1-код маркировки.

    Понимает и скобочную запись «(01)…(21)…», и строку с разделителями
    GS. Возвращает идентификаторы применения, GTIN, серийный номер и
    даты из AI 11 (изготовление) и AI 17 (срок годности).
    """
    text = str(code or "").strip()
    if not text:
        return None

    ai: dict[str, str] = {}

    if "(01)" in text or text.startswith("(01)"):
        gtin_match = re.search(r"\(01\)(\d{14})", text)
        if not gtin_match:
            return None
        gtin = gtin_match.group(1)
        for match in re.finditer(r"\((\d{2,4})\)([^()]*)", text):
            ai[match.group(1)] = match.group(2).strip()
        serial = ai.get("21", "")
    else:
        # Строка без скобок: 01 + 14 цифр, затем 21 + серийник до GS.
        head = re.match(r"^01(\d{14})21([^%s]*)" % _GS, text)
        if not head:
            return None
        gtin = head.group(1)
        serial = head.group(2)
        ai["01"] = gtin
        ai["21"] = serial
        for part in text.split(_GS)[1:]:
            if not part:
                continue
            prefix_length = 4 if part.startswith("800") else 2
            prefix = part[:prefix_length]
            if prefix.isdigit():
                ai[prefix] = part[prefix_length:]

    if not gtin or not gtin.isdigit() or len(gtin) != 14:
        return None

    return {
        "raw": text.replace(_GS, ""),
        "gtin": gtin,
        "serial": serial,
        "produced_at": ai.get("11", ""),
        "expires_at": ai.get("17", ""),
        "ai": ai,
    }


def build_human_readable(code: str) -> str:
    """Скобочная запись кода для предпросмотра на этикетке."""
    parsed = parse_gs1(code)
    if not parsed:
        return str(code or "").strip()
    parts = [f"(01){parsed['gtin']}", f"(21){parsed['serial']}"]
    for key in sorted(parsed["ai"]):
        if key in ("01", "21"):
            continue
        value = parsed["ai"][key]
        if value:
            parts.append(f"({key}){value}")
    return "".join(parts)
