"""Рисует эксклюзивный набор ECLIPSE Signature и собирает manifest.json.

Все 67 иконок нарисованы с нуля для ECLIPSE: никаких сторонних контуров и
лицензий. Единый язык набора — тонкая золотая линия, «искра» на орбите
(золотая точка с тёмным ободком) и мотив затмения в ключевых разделах.

Запуск только при правке иконок (из корня репозитория):
    python scripts/make_brand_icons.py
    python scripts/build_brand_icons.py --force
"""
from __future__ import annotations

import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "bot" / "assets" / "brand_icons"
SVG_DIR = OUT / "svg"

ORIGIN = "ECLIPSE original"
GOLD_HOT = "url(#eclipseGoldHot)"


def _n(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _pt(cx: float, cy: float, r: float, angle: float) -> tuple[float, float]:
    a = math.radians(angle)
    return (cx + r * math.cos(a), cy - r * math.sin(a))


def arc(cx: float, cy: float, r: float, a_from: float, a_to: float) -> str:
    """Дуга окружности; угол в градусах, 90 — верх, против часовой — к большему углу."""
    x0, y0 = _pt(cx, cy, r, a_from)
    x1, y1 = _pt(cx, cy, r, a_to)
    delta = a_to - a_from
    span = abs(delta) % 360
    large = 1 if span > 180 else 0
    sweep = 0 if delta > 0 else 1
    return f"M{_n(x0)} {_n(y0)}A{_n(r)} {_n(r)} 0 {large} {sweep} {_n(x1)} {_n(y1)}"


def ring_gap(cx: float, cy: float, r: float, gap_from: float = 20, gap_to: float = 70) -> str:
    """Почти полное кольцо с разрывом в верхней правой четверти — орбита затмения."""
    return arc(cx, cy, r, gap_to, gap_from + 360)


def gem(x: float, y: float, r: float = 1.1) -> str:
    """Золотая точка-искра с тёмным ободком для читаемости на любых кнопках."""
    sw = 0.7 if r < 1.2 else 0.85
    return (
        f'<circle cx="{_n(x)}" cy="{_n(y)}" r="{_n(r)}" fill="{GOLD_HOT}" '
        f'stroke="#3B260D" stroke-width="{sw}"/>'
    )


def diamond(x: float, y: float, half: float = 1.8) -> str:
    side = half * math.sqrt(2)
    return (
        f'<rect x="{_n(x - side / 2)}" y="{_n(y - side / 2)}" width="{_n(side)}" height="{_n(side)}" '
        f'rx="0.5" transform="rotate(45 {_n(x)} {_n(y)})" fill="{GOLD_HOT}" '
        'stroke="#3B260D" stroke-width="0.85"/>'
    )


def spark4(cx: float, cy: float, outer: float, inner: float, attrs: str = "") -> str:
    pts = []
    for k in range(8):
        r = outer if k % 2 == 0 else inner
        x, y = _pt(cx, cy, r, 90 + k * 45)
        pts.append(f"{_n(x)} {_n(y)}")
    return f'<path d="M{"L".join(pts)}Z" {attrs}/>'


def star_path(cx: float, cy: float, outer: float, inner: float, rot: float = 90) -> str:
    pts = []
    for k in range(10):
        r = outer if k % 2 == 0 else inner
        x, y = _pt(cx, cy, r, rot + k * 36)
        pts.append(f"{_n(x)} {_n(y)}")
    return f"M{'L'.join(pts)}Z"


def gear_teeth(cx: float, cy: float, r_in: float, r_out: float, count: int = 8) -> str:
    parts = []
    for k in range(count):
        ang = 90 + k * (360 / count)
        x0, y0 = _pt(cx, cy, r_in, ang)
        x1, y1 = _pt(cx, cy, r_out, ang)
        parts.append(f"M{_n(x0)} {_n(y0)}L{_n(x1)} {_n(y1)}")
    return "".join(parts)


def arrow_tip(cx: float, cy: float, r: float, angle: float, direction: int,
              size: float = 2.5, spread: float = 30) -> str:
    """Наконечник на конце дуги; direction=+1 — по росту угла, -1 — по убыванию."""
    x, y = _pt(cx, cy, r, angle)
    a = math.radians(angle)
    dx = -math.sin(a) * direction
    dy = -math.cos(a) * direction
    back = math.atan2(-dy, -dx)
    sp = math.radians(spread)
    p1 = (x + size * math.cos(back + sp), y + size * math.sin(back + sp))
    p2 = (x + size * math.cos(back - sp), y + size * math.sin(back - sp))
    return f"M{_n(p1[0])} {_n(p1[1])}L{_n(x)} {_n(y)}L{_n(p2[0])} {_n(p2[1])}"


ORBIT = ring_gap(12, 12, 8.3)
ORBIT_STAR = _pt(12, 12, 8.3, 45)

# ── 67 оригинальных иконок ───────────────────────────────────────────────────

ART: dict[str, str] = {}

ART["back"] = 'M20 12H4.7M11.2 5.4 4.6 12l6.6 6.6'

ART["home"] = (
    'M3.2 11.4 12 4l8.8 7.4'
    'M5.5 10.2v9.1a1.8 1.8 0 0 0 1.8 1.8h9.4a1.8 1.8 0 0 0 1.8-1.8v-9.1'
    'M9.4 21.1v-5.7a2.6 2.6 0 0 1 5.2 0v5.7'
    + gem(12, 7.6, 1.05)
)

ART["keys"] = (
    '<circle cx="7.3" cy="12" r="3.5"/>'
    + gem(7.3, 12, 1.05)
    + 'M10.8 12h9.7M15.9 12v2.9M18.6 12v4.1'
)

ART["connect"] = (
    f'<path d="{ORBIT}"/>'
    + gem(*ORBIT_STAR, 1.3)
    + 'M13.9 6.1 8.4 12.9h3.8l-1 5 5.7-6.9h-3.9z'
)

ART["buy"] = (
    'M5.2 8.2h13.6l.9 11.1a1.9 1.9 0 0 1-1.9 2.1H6.2a1.9 1.9 0 0 1-1.9-2.1z'
    'M8.8 8V6.8a3.2 3.2 0 0 1 6.4 0V8'
    '<circle cx="12" cy="14.3" r="2.25"/>'
    + gem(12.8, 13.5, 1.15)
)

ART["pay"] = (
    '<rect x="3.4" y="5.6" width="17.2" height="12.8" rx="2.8"/>'
    'M3.4 9.5h17.2'
    '<rect x="6.4" y="12.4" width="3.8" height="2.8" rx="1"/>'
    + gem(17.4, 14.4, 1.15)
)

ART["balance"] = (
    '<rect x="3.4" y="6.4" width="17.2" height="14.2" rx="2.8"/>'
    'M20.6 10.6h-3.8a2.5 2.5 0 0 0 0 5h3.8'
    + gem(16.6, 13.1, 1.05)
)

ART["trial"] = (
    '<rect x="4.2" y="10.2" width="15.6" height="10.6" rx="1.8"/>'
    '<rect x="2.9" y="6.8" width="18.2" height="3.6" rx="1.5"/>'
    'M12 6.8v14'
    'M12 6.6C10.8 3 5.6 3 5.6 5.9c0 1.6 3.2 1.3 6.4.7'
    'M12 6.6C13.2 3 18.4 3 18.4 5.9c0 1.6-3.2 1.3-6.4.7'
    + gem(12, 12.6, 1.05)
)

ART["profile"] = (
    '<circle cx="12" cy="8.1" r="3.3"/>'
    'M4.6 20.4c.3-4.2 3.3-6.8 7.4-6.8s7.1 2.6 7.4 6.8'
    + gem(19.7, 5.2, 1.15)
)

ART["users"] = (
    '<circle cx="9.4" cy="8.8" r="3.2"/>'
    'M3.8 20.4c.2-3.8 2.5-6.2 5.6-6.2s5.4 2.4 5.6 6.2'
    'M14.8 5.9a3.1 3.1 0 0 1 0 5.9'
    'M16.6 14.5c2.3.7 3.8 2.8 4 5.9'
    + gem(18.1, 4.9, 1.0)
)

ART["support"] = (
    'M4.2 13.6v-1.6a7.8 7.8 0 0 1 15.6 0v1.6'
    '<rect x="3.3" y="12.8" width="3.3" height="6.2" rx="1.65"/>'
    '<rect x="17.4" y="12.8" width="3.3" height="6.2" rx="1.65"/>'
    'M19 18.6c-.7 1.7-2.4 2.4-4.8 2.2'
    + gem(13.8, 20.9, 1.0)
)

ART["guide"] = (
    'M12 6.1C10.2 4.7 7 4.3 3.8 4.9v13.4c3.2-.6 6.4-.2 8.2 1.2 '
    '1.8-1.4 5-1.8 8.2-1.2V4.9c-3.2-.6-6.4-.2-8.2 1.2z'
    'M12 6.1v13.4'
    'M6.4 8.3c1.2-.1 2.3.1 3.3.5M6.4 11.4c1.2-.1 2.3.1 3.3.5'
    'M14.4 8.8c1.1-.4 2.1-.6 3.2-.5'
    + gem(17.1, 14.7, 1.05)
)

ART["ai"] = (
    '<rect x="4.4" y="7.4" width="15.2" height="12.2" rx="3.4"/>'
    'M12 7.3V4.5'
    + gem(12, 3.6, 1.05)
    + gem(9.0, 12.2, 1.05)
    + gem(15.0, 12.2, 1.05)
    + 'M9.2 15.9c.9.8 1.8 1.2 2.8 1.2s1.9-.4 2.8-1.2'
    + 'M4.4 11.6h-.8a1 1 0 0 0-1 1v1.6a1 1 0 0 0 1 1h.8'
    + 'M19.6 11.6h.8a1 1 0 0 1 1 1v1.6a1 1 0 0 1-1 1h-.8'
)

ART["settings"] = (
    f'<path d="{gear_teeth(12, 12, 6.0, 8.1)}" stroke-width="2.4"/>'
    '<circle cx="12" cy="12" r="5.5"/>'
    + gem(12, 12, 1.5)
)

ART["devices"] = (
    '<rect x="6.2" y="2.9" width="11.6" height="18.2" rx="2.9"/>'
    + gem(12, 5.5, 0.85)
    + '<circle cx="12" cy="11.9" r="2.6"/>'
    + gem(12, 11.9, 1.15)
    + 'M10.4 18.2h3.2'
)

ART["app"] = (
    '<rect x="6.8" y="2.8" width="10.4" height="18.4" rx="2.7"/>'
    'M12 8.1v5.7M9.4 11.2 12 13.8l2.6-2.6'
    + gem(12, 18.2, 0.9)
)

ART["site"] = (
    '<rect x="3.2" y="4.6" width="17.6" height="14.8" rx="2.8"/>'
    'M3.2 8.5h17.6'
    '<circle cx="12" cy="14.2" r="3.2"/>'
    'M8.8 14.2h6.4'
    'M12 11c-1.15 1.8-1.15 4.6 0 6.4M12 11c1.15 1.8 1.15 4.6 0 6.4'
    + gem(6.2, 6.55, 0.7)
)

ART["news"] = (
    'M4 6.2a2 2 0 0 1 2-2h11.6a2 2 0 0 1 2 2v12.3a2 2 0 0 0 2 2H6a2 2 0 0 1-2-2z'
    'M7.2 9.1h6.1M7.2 12h4.1M7.2 14.9h4.1'
    '<rect x="14.2" y="8.9" width="3.6" height="3.8" rx="1"/>'
    + gem(16, 10.8, 0.85)
)

ART["channel"] = (
    'M8.8 21 12 11.2 15.2 21'
    'M9.9 18.2h4.2'
    + gem(12, 10.4, 1.25)
    + f'<path d="{arc(12, 10.4, 3.6, 140, 220)}{arc(12, 10.4, 3.6, 40, -40)}'
      f'{arc(12, 10.4, 5.6, 130, 230)}{arc(12, 10.4, 5.6, 50, -50)}"/>'
)

ART["broadcast"] = (
    'M3.2 9.6v4.8l3.4.8L15.8 19V5L6.6 8.8z'
    'M7.2 15.3v3.4a1.5 1.5 0 0 0 1.5 1.5h1.3'
    + f'<path d="{arc(16.2, 12, 2.9, 40, -40)}{arc(16.2, 12, 5.0, 45, -45)}"/>'
)

ART["promo"] = (
    'M4 4.2h6.4l10 10-6.2 6.2L4 10.4z'
    + gem(7.4, 7.6, 1.0)
)

ART["collab"] = (
    '<circle cx="9" cy="12" r="5.2"/>'
    '<circle cx="15" cy="12" r="5.2"/>'
    + diamond(12, 12, 1.35)
)

ART["game"] = (
    '<rect x="4.6" y="4.8" width="14.8" height="15.4" rx="2.8"/>'
    'M19.6 8.2V5.2'
    + gem(19.8, 4.2, 1.05)
    + '<rect x="7.2" y="8" width="9.6" height="6.4" rx="1.4"/>'
    + gem(9.7, 11.2, 0.85)
    + gem(12, 11.2, 0.85)
    + gem(14.3, 11.2, 0.85)
    + 'M8.4 17.2h7.2'
)

ART["palette"] = (
    '<circle cx="12" cy="12" r="8.3"/>'
    '<circle cx="9.2" cy="14.6" r="1.9"/>'
    + gem(8.0, 8.8, 0.95)
    + gem(11.8, 6.7, 0.95)
    + gem(15.5, 9.0, 0.95)
    + gem(15.9, 12.9, 0.95)
)

ART["license"] = (
    'M9.4 8.2V6.7a2.6 2.6 0 0 1 5.2 0v1.5'
    + gem(12, 8.2, 1.05)
    + '<rect x="3.2" y="8.4" width="17.6" height="12.2" rx="2.8"/>'
    + '<circle cx="8.8" cy="14.4" r="1.9"/>'
    + 'M13 12.8h4.6M13 16h3.2'
)

ART["id"] = (
    '<rect x="2.9" y="5.6" width="18.2" height="12.8" rx="2.8"/>'
    '<circle cx="9.2" cy="12" r="3.0"/>'
    + gem(9.2, 12, 1.2)
    + 'M13.8 10.2h4.6M13.8 13.8h4.6'
)

ART["panel"] = (
    '<rect x="2.9" y="4.2" width="18.2" height="12.8" rx="2.6"/>'
    'M12 17v2.9M8.2 20.2h7.6'
    'M7 13.5v-3M10.4 13.5V8M13.8 13.5v-4.2'
    + gem(17.4, 9.0, 0.95)
)

ART["servers"] = (
    f'<path d="{ORBIT}"/>'
    + gem(*ORBIT_STAR, 1.3)
    + 'M12 3.9c-2.9 2.4-2.9 13.8 0 16.2M12 3.9c2.9 2.4 2.9 13.8 0 16.2'
    + 'M3.9 12h16.2'
)

ART["network"] = (
    '<ellipse cx="12" cy="12" rx="9" ry="4" transform="rotate(-32 12 12)"/>'
    '<ellipse cx="12" cy="12" rx="9" ry="4" transform="rotate(32 12 12)"/>'
    + gem(12, 12, 1.8)
)

ART["link"] = (
    '<rect x="3.6" y="9.4" width="10" height="5.2" rx="2.6" transform="rotate(-45 12 12)"/>'
    '<rect x="10.4" y="9.4" width="10" height="5.2" rx="2.6" transform="rotate(-45 12 12)"/>'
)

ART["shield"] = (
    'M12 3.4 19.4 6.1v5.3c0 4.2-2.9 7.5-7.4 9.2-4.5-1.7-7.4-5-7.4-9.2V6.1z'
    'M8.6 11.8l2.4 2.4 4.5-4.7'
    + gem(12, 6.4, 0.9)
)

ART["stats"] = (
    'M3.8 20.4h16.4'
    '<rect x="5.2" y="11.4" width="3.2" height="8" rx="1.2"/>'
    '<rect x="10.4" y="7.8" width="3.2" height="11.6" rx="1.2"/>'
    '<rect x="15.6" y="5.0" width="3.2" height="14.4" rx="1.2"/>'
    + gem(17.2, 3.6, 1.0)
)

ART["trend"] = (
    'M3.6 17.1 9.2 11.6l3.7 3.4 6.2-6.8'
    'M14.5 7.8l5.2-.4-.4 5.2'
    + gem(3.9, 17.0, 0.95)
)

ART["mail"] = (
    '<rect x="3.2" y="5.8" width="17.6" height="12.8" rx="2.8"/>'
    'M3.8 7.8 12 14l8.2-6.2'
    + gem(12, 16.5, 1.2)
)

ART["phone"] = (
    'M6.2 3.5c.8-.2 1.6.1 2.1.8l1.8 2.5c.5.7.4 1.7-.2 2.3l-1.1 1.1'
    'a12.4 12.4 0 0 0 5 5l1.1-1.1c.6-.6 1.6-.7 2.3-.2l2.5 1.8'
    'c.7.5 1 1.3.8 2.1l-.6 2.2a2.1 2.1 0 0 1-2.2 1.5C10.9 21 3 13.1 2.4 6.5'
    'a2.1 2.1 0 0 1 1.5-2.2z'
    + gem(19.2, 4.3, 1.05)
)

ART["copy"] = (
    'M4.6 15.8V8.2a2.6 2.6 0 0 1 2.6-2.6h.4'
    'M4.6 15.8v.8a2.6 2.6 0 0 0 2.6 2.6h2.8'
    '<rect x="7.4" y="3.2" width="12.8" height="16.8" rx="2.4"/>'
    '<rect x="10.2" y="1.9" width="6.2" height="3.4" rx="1.4"/>'
    'M10.8 9.6h6M10.8 13h6M10.8 16.4h3.6'
    + gem(16.9, 17.3, 0.95)
)

ART["edit"] = (
    'M4.6 16.2 16 4.8l3.2 3.2L7.8 19.4l-4.4 1z'
    'M13.9 6.9l3.2 3.2'
    + gem(17.5, 4.5, 0.9)
)

ART["folder"] = (
    'M3.2 6.4a2.2 2.2 0 0 1 2.2-2.2h4.1l2.1 2.3h6.8a2.2 2.2 0 0 1 2.2 2.2v9.2'
    'a2.2 2.2 0 0 1-2.2 2.2H5.4a2.2 2.2 0 0 1-2.2-2.2z'
    'M3.3 10h17.4'
    + gem(15.8, 14.6, 1.1)
)

ART["search"] = (
    '<circle cx="10.6" cy="10.6" r="6.3"/>'
    'M15.4 15.4 20.4 20.4'
    + gem(12.9, 8.3, 1.1)
)

ART["tools"] = (
    f'<path d="{arc(8.4, 15.6, 3.9, 255, 555)}" stroke-width="2.3"/>'
    'M11.3 12.7 19.2 4.8'
    + gem(19.5, 4.5, 1.05)
)

ART["info"] = (
    f'<path d="{ORBIT}"/>'
    + gem(*ORBIT_STAR, 1.25)
    + 'M12 11.2v6.2'
    + gem(12, 8.4, 1.0)
)

ART["eye"] = (
    'M3 12c2.1-3.5 5.1-5.9 9-5.9s6.9 2.4 9 5.9c-2.1 3.5-5.1 5.9-9 5.9S5.1 15.5 3 12z'
    '<circle cx="12" cy="12" r="3.3"/>'
    + gem(12, 12, 1.65)
)

ART["star"] = (
    f'<path d="{star_path(12, 12.3, 8.2, 3.6)}"/>'
    + gem(12, 12.3, 1.1)
)

ART["clock"] = (
    '<circle cx="12" cy="13.2" r="7.8"/>'
    'M12 3.6v1.8M9.8 3.2h4.4M17.3 6.7l1.5-1.6'
    'M12 9.2v4.3l2.7 1.7'
    + gem(12, 13.5, 1.0)
)

ART["calendar"] = (
    '<rect x="3.4" y="5.2" width="17.2" height="15.2" rx="2.8"/>'
    'M3.4 9.4h17.2'
    'M8 3.3v3.4M16 3.3v3.4'
    + gem(8.2, 12.8, 1.0)
    + gem(12, 12.8, 1.0)
    + gem(15.8, 12.8, 1.0)
    + gem(8.2, 16.5, 1.0)
    + gem(12, 16.5, 1.0)
    + gem(15.8, 16.5, 1.25)
)

ART["hourglass"] = (
    'M5.4 3.4h13.2M5.4 20.6h13.2'
    'M7.2 3.6c0 3.6 4.8 5.3 4.8 8.4s-4.8 4.8-4.8 8.4'
    'M16.8 3.6c0 3.6-4.8 5.3-4.8 8.4s4.8 4.8 4.8 8.4'
    + f'<path d="M9.4 17.3c1.7.8 3.5.8 5.2 0l-2.6 2.2z" fill="{GOLD_HOT}" '
      'stroke="#3B260D" stroke-width="0.7"/>'
    + gem(12, 14.9, 0.75)
)

ART["crown"] = (
    'M4.6 17.2 3.4 7.4l5 4L12 4.6l3.6 6.8 5-4-1.2 9.8z'
    'M5.4 20.4h13.2'
    + gem(3.9, 7.5, 1.0)
    + gem(12, 4.6, 1.1)
    + gem(20.1, 7.5, 1.0)
)

ART["history"] = (
    'M5.2 3.6h13.6v17.2l-2.27-1.3-2.27 1.3-2.26-1.3-2.27 1.3-2.26-1.3-2.27 1.3z'
    'M8.4 8.1h7.2M8.4 11.4h4.4'
    + gem(15.2, 15.3, 1.25)
)

ART["logs"] = (
    '<rect x="3.6" y="3.2" width="16.8" height="3.2" rx="1.6"/>'
    '<rect x="3.6" y="17.6" width="16.8" height="3.2" rx="1.6"/>'
    'M6.2 5.2v14.4M17.8 5.2v14.4'
    'M9 9.4h6M9 12.6h6M9 15.8h3.2'
    + gem(15.8, 15.6, 0.9)
)

ART["backup"] = (
    'M5.2 3.8h10.8l3.6 3.6v11.2a2 2 0 0 1-2 2H5.2a2 2 0 0 1-2-2V5.8a2 2 0 0 1 2-2z'
    '<rect x="7.2" y="3.8" width="7.2" height="4.8" rx="1"/>'
    '<rect x="7" y="12.2" width="10" height="6.4" rx="1.2"/>'
    + gem(12, 15.4, 1.15)
)

ART["download"] = (
    'M3.6 13.1v4.8a2.5 2.5 0 0 0 2.5 2.5h11.8a2.5 2.5 0 0 0 2.5-2.5v-4.8'
    'M12 3.6v10.2M7.8 9.8 12 14l4.2-4.2'
    + gem(12, 17.9, 1.0)
)

ART["attach"] = (
    'M7.6 4.4h9.2a5 5 0 0 1 5 5v5.2a5 5 0 0 1-5 5H6.2a4 4 0 0 1 0-8h11'
    'a2.6 2.6 0 0 1 0 5.2H8.4'
)

ART["chat"] = (
    'M12 4.2c4.9 0 8.8 3.2 8.8 7.4 0 4.2-3.9 7.4-8.8 7.4-1 0-2-.1-2.9-.4'
    'l-4.5 2 1.2-3.8C4 15.3 3.2 13.5 3.2 11.6 3.2 7.4 7.1 4.2 12 4.2z'
    + gem(8.5, 11.7, 0.95)
    + gem(12, 11.7, 0.95)
    + gem(15.5, 11.7, 0.95)
)

ART["ticket"] = (
    'M3.6 7.2a2 2 0 0 1 2-2h12.8a2 2 0 0 1 2 2v1.7a2.9 2.9 0 0 0 0 5.8v1.7'
    'a2 2 0 0 1-2 2H5.6a2 2 0 0 1-2-2v-1.7a2.9 2.9 0 0 0 0-5.8z'
    'M14.4 5.4v.8M14.4 8.4v1M14.4 11.2v1.6M14.4 14.6v1M14.4 17.4v.8'
    + gem(9.2, 12, 1.3)
)

ART["rocket"] = (
    'M12 2.9c2.7 1.7 4.4 4.8 4.4 8.4 0 2-.6 3.8-1.8 5.3H9.4'
    'c-1.2-1.5-1.8-3.3-1.8-5.3 0-3.6 1.7-6.7 4.4-8.4z'
    '<circle cx="12" cy="9.3" r="1.65"/>'
    + gem(12, 9.3, 0.9)
    + 'M7.6 12.8c-1.8.6-3 2-3.5 4.2l2.9-.5M16.4 12.8c1.8.6 3 2 3.5 4.2l-2.9-.5'
    + 'M10.1 17.1c.3 1.5 1 2.6 1.9 3.4 1-.8 1.6-1.9 2-3.4'
)

ART["more"] = (
    '<circle cx="12" cy="12" r="8.3"/>'
    + gem(8.2, 12, 1.15)
    + gem(12, 12, 1.15)
    + gem(15.8, 12, 1.15)
)

ART["close"] = (
    'M5.8 5.8 10.5 10.5M13.5 13.5l4.7 4.7M18.2 5.8l-4.7 4.7M10.5 13.5l-4.7 4.7'
    + gem(12, 12, 1.25)
)

ART["danger"] = (
    'M4.4 7.2h15.2'
    'M9.4 7V5.4a1.6 1.6 0 0 1 1.6-1.6h2a1.6 1.6 0 0 1 1.6 1.6V7'
    'M6.4 7.2 7.3 19.4a1.9 1.9 0 0 0 1.9 1.7h5.6a1.9 1.9 0 0 0 1.9-1.7l.9-12.2'
    'M10.2 10.6v6.8M13.8 10.6v6.8'
)

ART["lock"] = (
    'M7.5 10V7.4a4.5 4.5 0 0 1 9 0V10'
    '<rect x="4.6" y="10" width="14.8" height="10.4" rx="2.8"/>'
    + gem(12, 14.2, 1.35)
    + 'M12 14.8v2.5'
)

ART["unlock"] = (
    'M7.5 10V6.8a4.5 4.5 0 0 1 8.9-.7'
    '<rect x="4.6" y="10" width="14.8" height="10.4" rx="2.8"/>'
    + gem(12, 14.2, 1.35)
    + 'M12 14.8v2.5'
)

ART["modules"] = (
    'M4.3 8.8a2 2 0 0 1 2-2h3.1V5.9a2.15 2.15 0 0 1 4.3 0v.9h3.3a2 2 0 0 1 2 2v3.2h.4'
    'a2.15 2.15 0 0 1 0 4.3h-.4v2.6a2 2 0 0 1-2 2H6.3a2 2 0 0 1-2-2z'
    + gem(11.8, 13.6, 1.15)
)

ART["renew"] = (
    f'<path d="{arc(12, 12, 7.5, 150, 30)}"/>'
    f'<path d="{arrow_tip(12, 12, 7.5, 30, -1)}"/>'
    f'<path d="{arc(12, 12, 7.5, 330, 210)}"/>'
    f'<path d="{arrow_tip(12, 12, 7.5, 210, -1)}"/>'
)

ART["logout"] = (
    'M13.6 4.2H6.4a2 2 0 0 0-2 2v11.6a2 2 0 0 0 2 2h7.2'
    'M10.4 12h10.2M17 8.2l3.8 3.8-3.8 3.8'
    + gem(11.2, 14.2, 0.85)
)

ART["plus"] = (
    'M12 4.2v5.6M12 14.2v5.6M4.2 12h5.6M14.2 12h5.6'
    + diamond(12, 12, 1.8)
)

ART["minus"] = (
    'M4.2 12h5.6M14.2 12h5.6'
    + diamond(12, 12, 1.8)
)

ART["next"] = 'M4 12h15.4M13 5.6l6.4 6.4-6.4 6.4'

ART["generic"] = (
    spark4(10.8, 11.6, 7.6, 2.15)
    + gem(18.4, 5.3, 1.15)
    + spark4(17.6, 17.4, 2.8, 0.85,
             f'fill="{GOLD_HOT}" stroke="#3B260D" stroke-width="0.8"')
)

CATALOG = [
    ("back", "⬅️", "back"),
    ("home", "🏠", "home"),
    ("keys", "🔑", "keys"),
    ("connect", "⚡", "connect"),
    ("buy", "🛒", "buy"),
    ("pay", "💳", "pay"),
    ("balance", "💰", "balance"),
    ("trial", "🎁", "trial"),
    ("profile", "👤", "profile"),
    ("users", "👥", "users/referral"),
    ("support", "🎧", "support"),
    ("guide", "📖", "guide"),
    ("ai", "🤖", "ai"),
    ("settings", "⚙️", "settings"),
    ("devices", "📱", "devices"),
    ("app", "📲", "app"),
    ("site", "🌐", "site/language"),
    ("news", "📰", "news"),
    ("channel", "📡", "channel"),
    ("broadcast", "📣", "broadcast/marketing"),
    ("promo", "🏷️", "promo"),
    ("collab", "🤝", "collab"),
    ("game", "🎰", "game"),
    ("palette", "🎨", "palette"),
    ("license", "🪪", "license"),
    ("id", "🆔", "id"),
    ("panel", "🖥️", "panel"),
    ("servers", "🌍", "servers"),
    ("network", "🛰️", "network"),
    ("link", "🔗", "link"),
    ("shield", "🛡️", "shield"),
    ("stats", "📊", "stats"),
    ("trend", "📈", "trend"),
    ("mail", "✉️", "mail"),
    ("phone", "📞", "phone"),
    ("copy", "📋", "copy"),
    ("edit", "✏️", "edit"),
    ("folder", "📂", "folder"),
    ("search", "🔍", "search"),
    ("tools", "🛠️", "tools"),
    ("info", "ℹ️", "info"),
    ("eye", "👁️", "eye"),
    ("star", "⭐", "star"),
    ("clock", "⏱️", "clock"),
    ("calendar", "📅", "calendar"),
    ("hourglass", "⏳", "hourglass"),
    ("crown", "👑", "crown"),
    ("history", "🧾", "history"),
    ("logs", "📜", "logs"),
    ("backup", "💾", "backup"),
    ("download", "📥", "download"),
    ("attach", "📎", "attach"),
    ("chat", "💬", "chat"),
    ("ticket", "🎫", "ticket"),
    ("rocket", "🚀", "rocket"),
    ("more", "❓", "more"),
    ("close", "✖️", "close"),
    ("danger", "🗑️", "danger"),
    ("lock", "🔒", "lock"),
    ("unlock", "🔓", "unlock"),
    ("modules", "🧩", "modules"),
    ("renew", "🔄", "renew"),
    ("logout", "🚪", "logout"),
    ("plus", "➕", "plus"),
    ("minus", "➖", "minus"),
    ("next", "➡️", "next"),
    ("generic", "✨", "generic"),
]


def norm_key(emoji: str) -> str:
    return (emoji or "").replace("\ufe0f", "")


def build_svg(art: str) -> str:
    # ART — это смесь SVG-элементов (точки, звёзды) и «сырых» команд пути.
    # Оборачиваем команды пути в <path>, чтобы в документ попал корректный SVG.
    parts: list[str] = []
    i = 0
    while i < len(art):
        if art[i] == "<":
            j = art.index(">", i)
            parts.append(art[i:j + 1])
            i = j + 1
        else:
            j = art.find("<", i)
            if j < 0:
                j = len(art)
            data = art[i:j].strip()
            if data:
                parts.append(f'<path d="{data}"/>')
            i = j
    elements = "\n    ".join(parts)
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 24 24">
  <!-- ECLIPSE original artwork: drawn from scratch for the ECLIPSE project -->
  <defs>
    <linearGradient id="eclipseGold" x1="3" y1="2" x2="21" y2="22" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#FFF4CC"/>
      <stop offset="0.34" stop-color="#F8D98F"/>
      <stop offset="0.68" stop-color="#DEAB52"/>
      <stop offset="1" stop-color="#B77C2B"/>
    </linearGradient>
    <linearGradient id="eclipseGoldHot" x1="4" y1="4" x2="20" y2="20" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="#FFFAE8"/>
      <stop offset="1" stop-color="#F1C567"/>
    </linearGradient>
  </defs>
  <g fill="none" stroke="#3B260D" stroke-width="2.0" stroke-linecap="round" stroke-linejoin="round" opacity="0.92">
    {elements}
  </g>
  <g fill="none" stroke="url(#eclipseGold)" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">
    {elements}
  </g>
</svg>
'''


def main() -> None:
    SVG_DIR.mkdir(parents=True, exist_ok=True)
    names = [name for name, _, _ in CATALOG]
    if sorted(names) != sorted(ART):
        missing = sorted(set(names) - set(ART))
        extra = sorted(set(ART) - set(names))
        raise SystemExit(f"Каталог и арт не совпадают: без арта {missing}, лишние {extra}")
    icons = []
    for name, emoji, kind in CATALOG:
        art = ART[name].strip()
        if "lucide" in art.lower():
            raise SystemExit(f"В иконке {name} найден сторонний источник")
        svg = build_svg(art)
        (SVG_DIR / f"{name}.svg").write_text(svg, encoding="utf-8")
        icons.append({
            "name": name,
            "kind": kind,
            "emoji": emoji,
            "key": norm_key(emoji),
            "file": f"png/{name}.png",
            "svg": f"svg/{name}.svg",
            "source": ORIGIN,
        })
    keys = [i["key"] for i in icons]
    if len(keys) != len(set(keys)):
        raise SystemExit("Эмодзи-ключи повторяются")
    manifest = {
        "title": "ECLIPSE Signature",
        "short_name": "eclipse_signature",
        "version": 2,
        "edition": "Exclusive",
        "canvas": 100,
        "description": (
            "Эксклюзивный набор ECLIPSE Signature: 67 оригинальных золотых иконок, "
            "нарисованных с нуля для бота ECLIPSE Unlimited."
        ),
        "origin": ORIGIN,
        "license": "ECLIPSE original artwork; no third-party icon sources",
        "icons": icons,
    }
    (OUT / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"Нарисовано иконок: {len(icons)} — {ORIGIN}")
    print("Ключи:", " ".join(keys))


if __name__ == "__main__":
    main()
