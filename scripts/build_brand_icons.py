"""Собирает PNG-иконки, контактный лист и превью меню из SVG-исходников ECLIPSE Signature.

Исходники и manifest лежат в bot/assets/brand_icons. Скрипт нужен только при
добавлении/правке иконок; бот использует уже готовые PNG из manifest.json.

Требования: Pillow (из requirements.txt) и установленный Chrome/Chromium/Edge.
Запуск:  python scripts/build_brand_icons.py
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "bot" / "assets" / "brand_icons"
MANIFEST = ASSETS / "manifest.json"
SVG_DIR = ASSETS / "svg"
PNG_DIR = ASSETS / "png"

GOLD = (243, 201, 120)
GOLD_DIM = (184, 143, 76)
CHAMPAGNE = (255, 229, 168)
WHITE = (246, 243, 236)
MUTED = (176, 168, 158)
BG_TOP = (10, 10, 16)
BG_BOTTOM = (22, 18, 28)
SURFACE = (25, 23, 33)
SURFACE_2 = (30, 27, 39)
BORDER = (69, 55, 35)


def load_manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def find_browser(explicit: str | None = None) -> str:
    candidates = []
    if explicit:
        candidates.append(explicit)
    for env_name in ("CHROME_PATH", "BROWSER_PATH"):
        if os.environ.get(env_name):
            candidates.append(os.environ[env_name])
    if sys.platform == "win32":
        for base in (
            os.environ.get("PROGRAMFILES", r"C:\Program Files"),
            os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
            os.environ.get("LOCALAPPDATA", ""),
        ):
            if not base:
                continue
            candidates += [
                str(Path(base) / "Google/Chrome/Application/chrome.exe"),
                str(Path(base) / "Microsoft/Edge/Application/msedge.exe"),
                str(Path(base) / "Chromium/Application/chrome.exe"),
            ]
    elif sys.platform == "darwin":
        candidates += [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ]
    else:
        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(name)
            if found:
                candidates.append(found)
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    raise RuntimeError(
        "Не найден Chrome/Chromium/Edge. Укажите путь через --browser или переменную CHROME_PATH."
    )


def _inline_svg(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    start = text.find("<svg")
    if start < 0:
        raise ValueError(f"В файле нет <svg>: {path}")
    return text[start:]


def render_pngs(manifest: dict, browser: str, force: bool = False) -> None:
    PNG_DIR.mkdir(parents=True, exist_ok=True)
    icons = manifest["icons"]
    todo = [i for i in icons if force or not (ROOT / "bot/assets/brand_icons" / i["file"]).exists()]
    if not todo:
        print(f"PNG уже собраны: {len(icons)} шт.")
        return

    cols = 6
    cell = 100
    rows = math.ceil(len(icons) / cols)
    cells = []
    for icon in icons:
        svg = _inline_svg(SVG_DIR / f"{icon['name']}.svg")
        cells.append(f'<div class="cell">{svg}</div>')
    html = (
        "<!doctype html><html><head><meta charset='utf-8'><style>"
        "html,body{margin:0;padding:0;background:transparent;overflow:hidden}"
        f".grid{{display:grid;grid-template-columns:repeat({cols},{cell}px);width:{cols * cell}px}}"
        f".cell{{width:{cell}px;height:{cell}px;overflow:hidden}}"
        ".cell svg{display:block;width:100px;height:100px}"
        "</style></head><body><div class='grid'>" + "".join(cells) + "</div></body></html>"
    )

    with tempfile.TemporaryDirectory(prefix="eclipse-icons-") as tmp:
        tmp_path = Path(tmp)
        page = tmp_path / "sheet.html"
        shot = tmp_path / "sheet.png"
        profile = tmp_path / "profile"
        page.write_text(html, encoding="utf-8")
        args = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--hide-scrollbars",
            "--force-device-scale-factor=1",
            f"--window-size={cols * cell},{rows * cell}",
            "--default-background-color=00000000",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            f"--user-data-dir={profile}",
            f"--screenshot={shot}",
            page.as_uri(),
        ]
        proc = subprocess.run(
            args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0 or not shot.exists():
            raise RuntimeError("Chrome не смог отрисовать лист SVG")
        sheet = Image.open(shot).convert("RGBA")
        if sheet.size != (cols * cell, rows * cell):
            raise RuntimeError(
                f"Неожиданный размер отрисовки: {sheet.size}, ожидался {(cols * cell, rows * cell)}"
            )
        for index, icon in enumerate(icons):
            col, row = index % cols, index // cols
            tile = sheet.crop((col * cell, row * cell, (col + 1) * cell, (row + 1) * cell))
            # Убираем случайный шум полностью прозрачных пикселей у краёв.
            alpha = tile.getchannel("A")
            bbox = alpha.getbbox()
            if bbox is None:
                raise RuntimeError(f"Пустая иконка: {icon['name']}")
            if bbox[0] < 2 or bbox[1] < 2 or bbox[2] > 98 or bbox[3] > 98:
                raise RuntimeError(f"Иконка выходит за безопасные поля: {icon['name']} ({bbox})")
            out = PNG_DIR / f"{icon['name']}.png"
            tile.save(out, format="PNG", optimize=True)
            if out.stat().st_size > 64 * 1024:
                raise RuntimeError(f"PNG больше 64 КБ: {out.name}")
    print(f"PNG собраны: {len(todo)} шт.")


def font(size: int, bold: bool = False, display: bool = False) -> ImageFont.FreeTypeFont:
    if sys.platform == "win32":
        names = []
        if display:
            names += ["georgia.ttf", "georgiab.ttf", "times.ttf"]
        if bold:
            names += ["segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"]
        else:
            names += ["segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"]
        for name in names:
            path = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / name
            if path.exists():
                try:
                    return ImageFont.truetype(str(path), size)
                except OSError:
                    pass
    for path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ):
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                pass
    return ImageFont.load_default()


def _gradient(size: tuple[int, int], top=BG_TOP, bottom=BG_BOTTOM) -> Image.Image:
    w, h = size
    img = Image.new("RGBA", (w, h), top + (255,))
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(1, h - 1)
        d.line(
            (0, y, w, y),
            fill=tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)) + (255,),
        )
    return img


def _spaced(draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: str, fnt, fill, spacing: int) -> int:
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=fnt, fill=fill)
        x += draw.textlength(ch, font=fnt) + spacing
    return x


def _icon(name: str, size: int) -> Image.Image:
    return Image.open(PNG_DIR / f"{name}.png").convert("RGBA").resize((size, size), Image.LANCZOS)


def build_contact_sheet(manifest: dict) -> None:
    icons = manifest["icons"]
    cols = 12
    cell_w, cell_h, gap = 150, 146, 12
    margin_x, header_h, footer_h = 80, 150, 70
    rows = math.ceil(len(icons) / cols)
    grid_w = cols * cell_w + (cols - 1) * gap
    grid_h = rows * cell_h + (rows - 1) * gap
    W = margin_x * 2 + grid_w
    H = header_h + grid_h + footer_h + 40
    img = _gradient((W, H))
    draw = ImageDraw.Draw(img)

    # Мягкое золотое свечение в правом верхнем углу.
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((W - 520, -360, W + 140, 300), fill=(214, 160, 74, 30))
    glow = glow.filter(ImageFilter.GaussianBlur(80))
    img.alpha_composite(glow)
    draw = ImageDraw.Draw(img)

    # Логотип-затмение.
    cx, cy = margin_x + 22, 62
    draw.ellipse((cx - 22, cy - 22, cx + 22, cy + 22), outline=GOLD, width=2)
    draw.ellipse((cx - 15, cy - 15, cx + 15, cy + 15), fill=(10, 10, 15, 255))
    draw.arc((cx - 22, cy - 22, cx + 22, cy + 22), 205, 325, fill=CHAMPAGNE, width=2)
    _spaced(draw, (margin_x + 60, 36), "ECLIPSE", font(31, bold=True), CHAMPAGNE, 6)
    _spaced(draw, (margin_x + 63, 74), "SIGNATURE ICONS", font(12, bold=True), GOLD_DIM, 3)

    title = "Эксклюзивные иконки ECLIPSE"
    f_title = font(24)
    tw = draw.textlength(title, font=f_title)
    draw.text((W - margin_x - tw, 46), title, font=f_title, fill=WHITE)
    sub = f"{len(icons)} оригинальных иконок · золотой контур · 100 × 100 px"
    f_sub = font(13)
    draw.text((W - margin_x - draw.textlength(sub, font=f_sub), 82), sub, font=f_sub, fill=MUTED)
    draw.line((margin_x, 112, W - margin_x, 112), fill=(*BORDER, 255), width=1)
    draw.line((margin_x, 112, margin_x + 240, 112), fill=GOLD, width=2)

    for index, icon in enumerate(icons):
        col, row = index % cols, index // cols
        x = margin_x + col * (cell_w + gap)
        y = header_h + row * (cell_h + gap)
        draw.rounded_rectangle((x, y, x + cell_w, y + cell_h), radius=16, fill=SURFACE, outline=(52, 45, 57, 255), width=1)
        draw.rounded_rectangle((x + 1, y + 1, x + cell_w - 1, y + 38), radius=15, fill=SURFACE_2)
        pic = _icon(icon["name"], 76)
        img.alpha_composite(pic, (x + (cell_w - 76) // 2, y + 22))
        label = icon["name"]
        f_label = font(13)
        lw = draw.textlength(label, font=f_label)
        draw.text((x + (cell_w - lw) / 2, y + 110), label, font=f_label, fill=WHITE)

    footer_y = header_h + grid_h + 34
    draw.line((margin_x, footer_y, W - margin_x, footer_y), fill=(45, 39, 49, 255), width=1)
    _spaced(draw, (margin_x, footer_y + 18), "ECLIPSE UNLIMITED", font(11, bold=True), GOLD_DIM, 3)
    note = "PNG 100 × 100 · прозрачный фон · Telegram custom emoji"
    f_note = font(12)
    draw.text((W - margin_x - draw.textlength(note, font=f_note), footer_y + 16), note, font=f_note, fill=MUTED)

    out = ASSETS / "preview.png"
    img.convert("RGB").save(out, format="PNG", optimize=True)
    print(f"Контактный лист: {out} ({W}×{H})")


def _rounded_button(
    img: Image.Image,
    box: tuple[int, int, int, int],
    label: str,
    icon_name: str,
    fill: tuple[int, int, int],
    outline: tuple[int, int, int],
    text_fill=WHITE,
    icon_size: int = 23,
    fnt=None,
) -> None:
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(box, radius=15, fill=fill + (255,), outline=outline + (255,), width=1)
    x0, y0, x1, y1 = box
    fnt = fnt or font(19, bold=True)
    icon = _icon(icon_name, icon_size)
    tw = draw.textlength(label, font=fnt)
    gap = 9
    total = icon_size + gap + tw
    start_x = x0 + (x1 - x0 - total) / 2
    img.alpha_composite(icon, (round(start_x), int((y0 + y1 - icon_size) / 2)))
    bbox = draw.textbbox((0, 0), label, font=fnt)
    th = bbox[3] - bbox[1]
    draw.text((start_x + icon_size + gap, (y0 + y1 - th) / 2 - bbox[1]), label, font=fnt, fill=text_fill)


def build_menu_preview(manifest: dict) -> None:
    W, H = 720, 1120
    img = _gradient((W, H), (8, 11, 16), (19, 16, 26))
    draw = ImageDraw.Draw(img)

    # Шапка превью.
    draw.text((64, 40), "ECLIPSE Unlimited", font=font(25, bold=True), fill=WHITE)
    draw.text((64, 78), "Превью меню с эксклюзивными иконками", font=font(15), fill=MUTED)
    badge = "EXCLUSIVE"
    fb = font(12, bold=True)
    bw = draw.textlength(badge, font=fb)
    bx = W - 64 - bw - 30
    draw.rounded_rectangle((bx, 48, W - 64, 78), radius=15, outline=GOLD, width=1)
    draw.text((bx + 15, 55), badge, font=fb, fill=CHAMPAGNE)

    # Премиальная карточка подписки.
    card = (48, 126, W - 48, 560)
    draw.rounded_rectangle(card, radius=28, fill=(20, 17, 26, 255), outline=(*GOLD_DIM, 255), width=2)
    draw.rounded_rectangle((56, 134, W - 56, 552), radius=23, outline=(52, 47, 55, 255), width=1)
    cx, cy = 104, 184
    draw.ellipse((cx - 24, cy - 24, cx + 24, cy + 24), outline=GOLD, width=3)
    draw.ellipse((cx - 16, cy - 16, cx + 16, cy + 16), fill=(9, 9, 13, 255))
    draw.arc((cx - 24, cy - 24, cx + 24, cy + 24), 205, 325, fill=CHAMPAGNE, width=3)
    _spaced(draw, (142, 156), "ECLIPSE", font(28, bold=True), CHAMPAGNE, 5)
    _spaced(draw, (144, 194), "UNLIMITED", font(10, bold=True), GOLD_DIM, 3)
    pw = 106
    draw.rounded_rectangle((W - 86 - pw, 166, W - 86, 200), radius=17, outline=GOLD, width=1)
    draw.text((W - 86 - pw + 22, 175), "PREMIUM", font=font(11, bold=True), fill=CHAMPAGNE)

    draw.text((96, 246), "Роман, всё работает", font=font(27, bold=True), fill=WHITE)
    draw.ellipse((W - 108, 260, W - 96, 272), fill=(86, 218, 128))
    draw.line((96, 300, W - 96, 300), fill=(88, 73, 52, 255), width=1)
    draw.line((96, 300, 328, 300), fill=GOLD, width=2)

    rows = [
        ("crown", "Статус", "Premium"),
        ("calendar", "Действует до", "6 января 2033"),
        ("hourglass", "Осталось", "2200 дней"),
        ("devices", "Устройства", "до 5"),
        ("balance", "Баланс", "1 035 471 ₽"),
    ]
    y = 316
    for icon_name, label, value in rows:
        draw.rounded_rectangle((84, y, W - 84, y + 36), radius=10, fill=(30, 27, 39, 255), outline=(67, 56, 42, 255), width=1)
        ic = _icon(icon_name, 20)
        img.alpha_composite(ic, (99, y + 8))
        draw.text((128, y + 8), label, font=font(14), fill=MUTED)
        fv = font(15, bold=True)
        vw = draw.textlength(value, font=fv)
        draw.text((W - 100 - vw, y + 7), value, font=fv, fill=WHITE)
        y += 38
    # Подпись бренда в карточке.
    draw.text((96, 522), "ECLIPSE UNLIMITED", font=font(9, bold=True), fill=GOLD_DIM)

    # Кнопки меню — один в один по смыслу с подписями бота.
    x0, x1 = 56, W - 56
    gap = 10
    half = (x1 - x0 - gap) // 2
    teal = ((25, 101, 127), (49, 146, 172))
    green = ((44, 125, 51), (86, 188, 89))
    row_specs = [
        [("connect", "Подключиться", (28, 138, 177), (67, 199, 232), WHITE)],
        [("keys", "Мои ключи", *teal, WHITE), ("buy", "Тарифы", *teal, WHITE)],
        [("pay", "Пополнить", *green, WHITE), ("users", "Пригласить", *teal, WHITE)],
        [("ai", "AI-помощник", *teal, WHITE), ("guide", "Инструкция", *teal, WHITE)],
        [("app", "Приложение", *teal, WHITE)],
        [("news", "Новости", (27, 69, 88), (58, 123, 148), WHITE), ("site", "Сайт", (27, 69, 88), (58, 123, 148), WHITE)],
        [("panel", "Админ-панель", *teal, WHITE)],
    ]
    y = 590
    for specs in row_specs:
        if len(specs) == 1:
            icon_name, label, fill, outline, text = specs[0]
            _rounded_button(img, (x0, y, x1, y + 58), label, icon_name, fill, outline, text)
        else:
            for i, spec in enumerate(specs):
                icon_name, label, fill, outline, text = spec
                bx0 = x0 if i == 0 else x0 + half + gap
                bx1 = x0 + half if i == 0 else x1
                _rounded_button(img, (bx0, y, bx1, y + 58), label, icon_name, fill, outline, text)
        y += 68

    draw.text((64, H - 42), "ECLIPSE  ·  меню бота", font=font(12), fill=GOLD_DIM)
    out = ASSETS / "preview_menu.png"
    img.convert("RGB").save(out, format="PNG", optimize=True)
    print(f"Превью меню: {out} ({W}×{H})")


def main() -> None:
    parser = argparse.ArgumentParser(description="Сборка фирменных иконок ECLIPSE")
    parser.add_argument("--browser", help="Путь к Chrome/Chromium/Edge")
    parser.add_argument("--force", action="store_true", help="Перерисовать все PNG даже если они есть")
    parser.add_argument("--skip-sheets", action="store_true", help="Не собирать preview.png и preview_menu.png")
    args = parser.parse_args()

    manifest = load_manifest()
    browser = find_browser(args.browser)
    render_pngs(manifest, browser, force=args.force)
    if not args.skip_sheets:
        build_contact_sheet(manifest)
        build_menu_preview(manifest)


if __name__ == "__main__":
    main()
