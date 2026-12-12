"""Раздел «Маркетплейсы»: товарные и транспортные этикетки.

Пакет содержит проверку кодов, версионируемые профили площадок,
генерацию PDF, хранение исходных документов, импорт таблиц и
адаптеры официальных API. Требования площадок не зашиты в интерфейс:
каждый макет — профиль с источником и датой проверки.
"""

MARKETPLACES: tuple[str, ...] = ("wildberries", "ozon", "yandex_market")

MARKETPLACE_TITLES: dict[str, str] = {
    "wildberries": "Wildberries",
    "ozon": "Ozon",
    "yandex_market": "Яндекс Маркет",
}

# Типы документов: товарная этикетка и этикетка отправки/поставки.
DOCUMENT_KINDS: tuple[str, ...] = ("product", "shipping")

__all__: list[str] = [
    "MARKETPLACES",
    "MARKETPLACE_TITLES",
    "DOCUMENT_KINDS",
]
