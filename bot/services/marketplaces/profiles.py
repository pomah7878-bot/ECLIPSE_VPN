"""Версионируемые профили этикеток.

Требования площадок не зашиты в код интерфейса. Профиль без официального
источника и даты проверки не считается подтверждённым: он доступен только
как черновик с пометкой «Требует проверки» и не может быть активирован.
"""
from __future__ import annotations

from typing import Any

from . import DOCUMENT_KINDS, MARKETPLACES

__all__ = [
    "REQUIRED_FIELD_NAMES",
    "builtin_profiles",
    "draft_profiles",
    "validate_profile",
    "profile_requirements",
]

# Поля товара, которые профиль вправе потребовать.
REQUIRED_FIELD_NAMES: frozenset[str] = frozenset(
    ("name", "manufacturer", "produced_at", "barcode", "gtin", "code")
)

_ORIENTATIONS = frozenset(("portrait", "landscape"))


def _profile(
    *,
    profile_id: str,
    marketplace: str,
    kind: str,
    name: str,
    width_mm: float,
    height_mm: float,
    required_fields: tuple[str, ...],
    source_url: str = "",
    verified_at: str | None = None,
    orientation: str = "portrait",
    version: int = 1,
) -> dict:
    return {
        "id": profile_id,
        "marketplace": marketplace,
        "kind": kind,
        "name": name,
        "version": version,
        "width_mm": float(width_mm),
        "height_mm": float(height_mm),
        "orientation": orientation,
        "source_url": source_url,
        "verified_at": verified_at,
        "requires_check": not (source_url and verified_at),
        "required_fields": list(required_fields),
    }


# Подтверждённые профили. Заполняются только после сверки с официальной
# страницей площадки или образцом из личного кабинета — см. Task 12.
_VERIFIED: tuple[dict, ...] = ()


def builtin_profiles() -> list[dict]:
    """Только подтверждённые профили: с официальным источником и датой."""
    return [
        dict(profile)
        for profile in _VERIFIED
        if not validate_profile(profile)
    ]


def draft_profiles() -> list[dict]:
    """Черновики макетов: помечены «Требует проверки» и не активируются."""
    return [
        dict(profile)
        for profile in _VERIFIED
        if profile.get("requires_check")
    ]


def validate_profile(profile: dict) -> list[str]:
    """Возвращает список проблем профиля. Пустой список — профиль годен."""
    problems: list[str] = []

    marketplace = str(profile.get("marketplace") or "")
    if marketplace not in MARKETPLACES:
        problems.append(f"Неизвестная площадка: {marketplace or 'не указана'}.")

    kind = str(profile.get("kind") or "")
    if kind not in DOCUMENT_KINDS:
        problems.append("Тип документа должен быть товарным или для отправки.")

    if not str(profile.get("name") or "").strip():
        problems.append("Укажите название макета.")

    for dimension in ("width_mm", "height_mm"):
        try:
            value = float(profile.get(dimension))
        except (TypeError, ValueError):
            problems.append(f"Размер {dimension} должен быть числом.")
            continue
        if value <= 0:
            problems.append(f"Размер {dimension} должен быть больше нуля.")

    orientation = str(profile.get("orientation") or "")
    if orientation not in _ORIENTATIONS:
        problems.append("Ориентация — книжная или альбомная.")

    required = profile.get("required_fields") or []
    if not isinstance(required, (list, tuple)):
        problems.append("Обязательные поля должны быть списком.")
    else:
        unknown = [field for field in required if field not in REQUIRED_FIELD_NAMES]
        if unknown:
            problems.append(f"Неизвестные обязательные поля: {', '.join(unknown)}.")

    if not str(profile.get("source_url") or "").strip():
        problems.append("Укажите официальный источник требований.")
    if not profile.get("verified_at"):
        problems.append("Укажите дату проверки требований.")

    if profile.get("requires_check"):
        problems.append("Макет ещё не подтверждён: доступен только как черновик.")

    return problems


def profile_requirements(profile: dict) -> set[str]:
    """Набор обязательных полей товара для макета."""
    required: Any = profile.get("required_fields") or []
    if not isinstance(required, (list, tuple)):
        return set()
    return {str(field) for field in required if str(field) in REQUIRED_FIELD_NAMES}
