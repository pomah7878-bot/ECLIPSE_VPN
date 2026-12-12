"""PDF этикеток: точный физический размер и раскладка на A4.

Размеры в миллиметрах переводятся в пункты в одном месте, чтобы
этикетка на термопринтере совпадала с заявленной. Текст не сжимается
ради штрихкода: если содержимое не помещается, возвращается ошибка.
"""
from __future__ import annotations

import io
import os
from typing import Any

from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from .codes import normalize_ean13

__all__ = [
    "render_label_pdf",
    "render_sheet_a4",
    "pdf_page_sizes",
]

A4_WIDTH_MM = 210.0
A4_HEIGHT_MM = 297.0
_MIN_MARGIN_MM = 2.0
_MAX_BARCODE_MM = 40.0

# Кириллица не входит во встроенные шрифты PDF, поэтому DejaVu Sans
# поставляется вместе с пакетом: одинаковый результат на Windows, Linux
# и в CI, без зависимости от системных шрифтов.
_FONT_NAME = "DejaVuSans"
_FONT_PATH = os.path.join(os.path.dirname(__file__), "fonts", "DejaVuSans.ttf")
_font_ready = False


def _ensure_font() -> str:
    """Регистрирует шрифт один раз. Без него русский текст печатается «■»."""
    global _font_ready
    if _font_ready:
        return _FONT_NAME
    if not os.path.exists(_FONT_PATH):
        raise ValueError(
            "Не найден шрифт для русских этикеток. Обновите приложение."
        )
    pdfmetrics.registerFont(TTFont(_FONT_NAME, _FONT_PATH))
    _font_ready = True
    return _FONT_NAME


def _mm_to_pt(value: float) -> float:
    return float(value) * mm


def _field_lines(fields: dict[str, Any]) -> list[tuple[str, str]]:
    """Пары «подпись → значение» в порядке вывода на этикетку."""
    order = (
        ("name", "Изделие"),
        ("manufacturer", "Изготовитель"),
        ("produced_at", "Дата изготовления"),
        ("brand", "Бренд"),
        ("sku", "Артикул"),
        ("size", "Размер"),
        ("color", "Цвет"),
        ("composition", "Состав"),
        ("batch", "Партия"),
        ("expires_at", "Срок годности"),
        ("gtin", "GTIN"),
        ("code", "Код маркировки"),
    )
    lines: list[tuple[str, str]] = []
    for key, label in order:
        value = str(fields.get(key) or "").strip()
        if value:
            lines.append((label, value))
    return lines


def _draw_text_block(
    pdf: canvas.Canvas,
    lines: list[tuple[str, str]],
    *,
    left: float,
    top: float,
    width: float,
    height: float,
    font_size: float,
) -> None:
    """Печатает подписи и значения. Переполнение — ValueError."""
    pdf.setFillColorRGB(0, 0, 0)
    line_height = font_size * 1.25
    available = max(height, 1.0)
    maximum_lines = int(available // line_height)
    if maximum_lines < 1:
        raise ValueError("Слишком маленькая этикетка: текст не помещается.")

    needed = 0
    prepared: list[tuple[str, list[str]]] = []
    for label, value in lines:
        text = f"{label}: {value}"
        chars_per_line = max(1, int(width // (font_size * 0.5)))
        chunks: list[str] = []
        remaining = text
        while remaining:
            chunks.append(remaining[:chars_per_line])
            remaining = remaining[chars_per_line:]
        prepared.append((label, chunks))
        needed += len(chunks)

    if needed > maximum_lines:
        raise ValueError(
            "Данные не помещаются на этикетку. Выберите другой размер "
            "или сократите поля."
        )

    cursor = top - font_size
    pdf.setFont(_ensure_font(), font_size)
    for _label, chunks in prepared:
        for chunk in chunks:
            pdf.drawString(left, cursor, chunk)
            cursor -= line_height


def _draw_barcode(
    pdf: canvas.Canvas,
    barcode: str,
    *,
    left: float,
    bottom: float,
    width: float,
    height: float,
) -> None:
    """Рисует EAN-13 полосами. Невалидный код — ValueError."""
    result = normalize_ean13(barcode)
    if not result["valid"]:
        raise ValueError(result["error"])

    digits = result["digits"]
    # Таблицы кодирования EAN-13: L, G и R.
    patterns = {
        "L": ("0001101", "0011001", "0010011", "0111101", "0100011",
              "0110001", "0101111", "0111011", "0110111", "0001011"),
        "G": ("0100111", "0110011", "0011011", "0100001", "0011101",
              "0111001", "0000101", "0010001", "0001001", "0010111"),
        "R": ("1110010", "1100110", "1101100", "1000010", "1011100",
              "1001110", "1010000", "1000100", "1001000", "1110100"),
    }
    parity = ("LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG",
              "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL")
    scheme = parity[int(digits[0])]
    left_bits = "101"
    for index, char in enumerate(digits[1:7]):
        left_bits += patterns[scheme[index]][int(char)]
    left_bits += "01010"
    right_bits = ""
    for char in digits[7:]:
        right_bits += patterns["R"][int(char)]
    right_bits += "101"

    bits = left_bits + right_bits
    module_width = width / len(bits)
    bar_height = height * 0.85
    pdf.setFillColorRGB(0, 0, 0)
    for index, bit in enumerate(bits):
        if bit == "1":
            pdf.rect(left + index * module_width, bottom + height - bar_height,
                     module_width * 1.02, bar_height, stroke=0, fill=1)

    label_size = max(4.0, min(7.0, height * 0.18))
    pdf.setFont(_ensure_font(), label_size)
    pdf.drawString(left, bottom, digits)


def _single_label(
    *,
    width_mm: float,
    height_mm: float,
    fields: dict[str, Any],
    barcode: str,
    watermark: str,
) -> bytes:
    if width_mm <= 0 or height_mm <= 0:
        raise ValueError("Размер этикетки должен быть больше нуля.")

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(_mm_to_pt(width_mm), _mm_to_pt(height_mm)))
    pdf.setLineWidth(0.2)
    pdf.rect(0, 0, _mm_to_pt(width_mm), _mm_to_pt(height_mm), stroke=1, fill=0)

    margin = _mm_to_pt(_MIN_MARGIN_MM)
    content_width = _mm_to_pt(width_mm) - 2 * margin
    content_height = _mm_to_pt(height_mm) - 2 * margin

    barcode_height = 0.0
    if barcode:
        barcode_height = _mm_to_pt(min(_MAX_BARCODE_MM, height_mm * 0.35))

    lines = _field_lines(fields)
    font_size = max(4.0, min(8.0, content_height / max(8, len(lines) * 4)))
    _draw_text_block(
        pdf,
        lines,
        left=margin,
        top=_mm_to_pt(height_mm) - margin,
        width=content_width,
        height=content_height - barcode_height,
        font_size=font_size,
    )

    if barcode:
        _draw_barcode(
            pdf, barcode,
            left=margin + content_width * 0.1,
            bottom=margin,
            width=content_width * 0.8,
            height=barcode_height,
        )

    if watermark:
        pdf.setFillGray(0.55)
        pdf.setFont(_ensure_font(), 6)
        pdf.drawString(margin, _mm_to_pt(height_mm) - margin - 6, watermark)

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def render_label_pdf(
    *,
    width_mm: float,
    height_mm: float,
    fields: dict[str, Any],
    barcode: str = "",
    copies: int = 1,
    watermark: str = "",
) -> bytes:
    """PDF из N страниц, каждая ровно width_mm × height_mm."""
    if int(copies) <= 0:
        raise ValueError("Количество этикеток должно быть больше нуля.")
    if int(copies) > 500:
        raise ValueError("За один раз можно напечатать не больше 500 этикеток.")

    page = _single_label(
        width_mm=width_mm, height_mm=height_mm,
        fields=fields, barcode=barcode, watermark=watermark,
    )
    if int(copies) == 1:
        return page

    from pypdf import PdfReader, PdfWriter

    template = PdfReader(io.BytesIO(page)).pages[0]
    writer = PdfWriter()
    for _ in range(int(copies)):
        writer.add_page(template)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def render_sheet_a4(
    *,
    width_mm: float,
    height_mm: float,
    fields: dict[str, Any],
    barcode: str = "",
    copies: int = 1,
    margin_mm: float = 5.0,
    watermark: str = "",
) -> bytes:
    """Лист A4 с этикетками заданного размера без масштабирования."""
    if int(copies) <= 0:
        raise ValueError("Количество этикеток должно быть больше нуля.")
    if width_mm <= 0 or height_mm <= 0:
        raise ValueError("Размер этикетки должен быть больше нуля.")

    usable_width = A4_WIDTH_MM - 2 * margin_mm
    usable_height = A4_HEIGHT_MM - 2 * margin_mm
    if width_mm > usable_width or height_mm > usable_height:
        raise ValueError("Этикетка больше листа A4.")

    columns = max(1, int(usable_width // width_mm))
    rows = max(1, int(usable_height // height_mm))
    per_page = columns * rows
    if per_page < 1:
        raise ValueError("Этикетка не помещается на лист A4.")

    # Кэшируем нарисованную страницу и вставляем её как форму нельзя без
    # отдельного модуля, поэтому рисуем заново: код детерминирован.
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(_mm_to_pt(A4_WIDTH_MM), _mm_to_pt(A4_HEIGHT_MM)))
    remaining = int(copies)
    while remaining > 0:
        placed = 0
        for row in range(rows):
            for column in range(columns):
                if placed >= remaining:
                    break
                x = _mm_to_pt(margin_mm + column * width_mm)
                y = _mm_to_pt(A4_HEIGHT_MM - margin_mm - (row + 1) * height_mm)
                pdf.saveState()
                pdf.translate(x, y)
                pdf.setLineWidth(0.2)
                pdf.rect(0, 0, _mm_to_pt(width_mm), _mm_to_pt(height_mm), stroke=1, fill=0)
                content_width = _mm_to_pt(width_mm) - 2 * _mm_to_pt(_MIN_MARGIN_MM)
                content_height = _mm_to_pt(height_mm) - 2 * _mm_to_pt(_MIN_MARGIN_MM)
                _draw_text_block(
                    pdf,
                    _field_lines(fields),
                    left=_mm_to_pt(_MIN_MARGIN_MM),
                    top=_mm_to_pt(height_mm) - _mm_to_pt(_MIN_MARGIN_MM),
                    width=content_width,
                    height=content_height,
                    font_size=max(4.0, min(8.0, content_height / 40)),
                )
                if watermark:
                    pdf.setFillGray(0.55)
                    pdf.setFont(_ensure_font(), 5)
                    pdf.drawString(_mm_to_pt(_MIN_MARGIN_MM), 2, watermark)
                pdf.restoreState()
                placed += 1
        remaining -= placed
        if remaining > 0:
            pdf.showPage()
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def pdf_page_sizes(data: bytes) -> list[tuple[float, float]]:
    """Размеры страниц PDF в пунктах — для проверки физического размера."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    sizes: list[tuple[float, float]] = []
    for page in reader.pages:
        box = page.mediabox
        sizes.append((float(box.width), float(box.height)))
    return sizes
