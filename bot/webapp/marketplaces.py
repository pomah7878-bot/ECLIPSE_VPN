"""HTTP-обработчики раздела «Маркетплейсы».

Доступ только для администраторов из ADMIN_IDS. Каждый метод проверяет
права сам: скрытие ссылки в интерфейсе защитой не считается.
"""
from __future__ import annotations

import html as _html
import io
import json
import logging
import os
from typing import Any

from aiohttp import web

from bot.services.marketplaces import MARKETPLACES, MARKETPLACE_TITLES

logger = logging.getLogger(__name__)

_TEMPLATES_DIR = os.path.join(os.path.dirname(__file__), "templates")
_TEMPLATE_PATH = os.path.join(_TEMPLATES_DIR, "marketplaces.html")

_MAX_UPLOAD_BYTES = 20 * 1024 * 1024


class _Forbidden(Exception):
    """Не администратор."""


def _client_ip(request: web.Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        # Последнее значение — адрес, добавленный прокси, а не подделанный клиентом.
        return forwarded.split(",")[-1].strip() or "unknown"
    return request.remote or "unknown"


def _check_admin(request: web.Request) -> int:
    """Возвращает telegram_id администратора или выбрасывает _Forbidden."""
    from bot.webapp.server import _get_telegram_id
    from bot.utils.admin import is_admin

    telegram_id = _get_telegram_id(request)
    if not telegram_id:
        raise _Unauthorized()
    if not is_admin(int(telegram_id)):
        raise _Forbidden()
    return int(telegram_id)


class _Unauthorized(Exception):
    """Не вошёл."""


def _feature_enabled() -> bool:
    """Доступен ли раздел маркетплейсов на этой установке.

    Раздел нужен владельцу продукта, а не клиентским инсталляциям бота:
    white-label админ не должен видеть инструмент маркировки товаров.
    Порядок: явный флаг (настройка или MARKETPLACES_ENABLED) важнее всего,
    иначе раздел включён только на главной установке (IS_LICENSE_SERVER).
    """
    from bot.services.license import is_license_server

    raw = (os.environ.get("MARKETPLACES_ENABLED", "") or "").strip().lower()
    if not raw:
        try:
            from database.requests import get_setting

            raw = (get_setting("marketplaces_enabled", "") or "").strip().lower()
        except Exception:
            raw = ""
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False

    try:
        return bool(is_license_server())
    except Exception:
        return False


def _error(message: str, status: int) -> web.Response:
    return web.json_response({"error": message}, status=status)


def _guard(request: web.Request) -> Any:
    """Общая проверка: авторизация, администратор, источник запроса."""
    if not _feature_enabled():
        return None, _error("not_found", 404)

    try:
        telegram_id = _check_admin(request)
    except _Unauthorized:
        return None, _error("unauthorized", 401)
    except _Forbidden:
        return None, _error("forbidden", 403)

    if request.method not in ("GET", "HEAD"):
        origin = request.headers.get("Origin", "")
        if origin:
            allowed = _allowed_origins()
            if allowed and origin.rstrip("/") not in allowed:
                return None, _error("bad_origin", 403)
        marker = request.headers.get("X-Requested-With", "")
        if marker != "marketplaces":
            return None, _error("csrf", 403)

    return telegram_id, None


def _allowed_origins() -> set[str]:
    try:
        from database.requests import get_effective_webapp_url
        base = (get_effective_webapp_url() or "").rstrip("/")
    except Exception:
        base = ""
    extra = os.environ.get("CORS_EXTRA_ORIGINS", "")
    origins = {base} if base else set()
    for item in extra.split(","):
        value = item.strip().rstrip("/")
        if value:
            origins.add(value)
    return {origin for origin in origins if origin}


def _rate_limit(request: web.Request, rule: str, limit: int, window: int) -> bool:
    from bot.webapp.ratelimit import rl_allowed, rl_record

    key = f"mp-{rule}:{_client_ip(request)}"
    if not rl_allowed(key, limit, window):
        return False
    rl_record(key)
    return True


def _json(payload: Any, status: int = 200) -> web.Response:
    response = web.json_response(payload, status=status)
    response.headers["Cache-Control"] = "no-store"
    return response


def _read_json(data: Any) -> dict:
    if not isinstance(data, dict):
        raise ValueError("Ожидается объект JSON.")
    return data


async def handle_page(request: web.Request) -> web.Response:
    """GET /marketplaces — страница раздела."""
    # Скрываем сам факт раздела на клиентских установках.
    if not _feature_enabled():
        return web.Response(text="Страница не найдена.", status=404)

    try:
        _check_admin(request)
    except _Unauthorized:
        return web.Response(text="Требуется вход.", status=401)
    except _Forbidden:
        return web.Response(text="Раздел доступен только администратору.", status=403)

    if not os.path.exists(_TEMPLATE_PATH):
        return web.Response(text="Страница не найдена.", status=404)

    with open(_TEMPLATE_PATH, "r", encoding="utf-8") as handle:
        content = handle.read()

    try:
        from database.requests import get_effective_brand_name
        brand = get_effective_brand_name() or "ECLIPSE"
        content = content.replace("{{brand}}", _html.escape(brand, quote=False))
    except Exception:
        content = content.replace("{{brand}}", "ECLIPSE")

    response = web.Response(text=content, content_type="text/html")
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


async def handle_overview(request: web.Request) -> web.Response:
    """GET /api/marketplaces/overview — состояние площадок и профилей."""
    _telegram_id, failure = _guard(request)
    if failure:
        return failure

    from bot.services.marketplaces.profiles import builtin_profiles, draft_profiles
    from database.db_marketplaces import get_connections, list_products

    connections = {row["marketplace"]: row for row in get_connections()}
    markets = []
    for market in MARKETPLACES:
        connection = connections.get(market, {})
        markets.append({
            "id": market,
            "title": MARKETPLACE_TITLES[market],
            "status": connection.get("status", "disconnected"),
            "scheme": connection.get("scheme", "fbs"),
            "last_checked_at": connection.get("last_checked_at"),
            "last_error": connection.get("last_error", ""),
        })

    return _json({
        "markets": markets,
        "profiles": builtin_profiles(),
        "drafts": draft_profiles(),
        "products_count": len(list_products(limit=500)),
    })


async def handle_products(request: web.Request) -> web.Response:
    """GET и POST /api/marketplaces/products."""
    _telegram_id, failure = _guard(request)
    if failure:
        return failure

    from database.db_marketplaces import create_product, list_products

    if request.method == "GET":
        return _json({
            "products": list_products(
                query=request.query.get("query", ""),
                marketplace=request.query.get("marketplace", ""),
            )
        })

    if not _rate_limit(request, "products", 60, 3600):
        return _error("rate_limited", 429)
    try:
        data = _read_json(await request.json())
        product_id = create_product(
            name=data.get("name", ""),
            manufacturer=data.get("manufacturer", ""),
            produced_at=data.get("produced_at", ""),
            brand=data.get("brand", ""),
            sku=data.get("sku", ""),
            gtin=data.get("gtin", ""),
            barcode=data.get("barcode", ""),
            size=data.get("size", ""),
            color=data.get("color", ""),
            composition=data.get("composition", ""),
            batch=data.get("batch", ""),
            expires_at=data.get("expires_at", ""),
            extra=data.get("extra") or {},
        )
    except ValueError as error:
        return _error(str(error), 400)
    return _json({"id": product_id}, status=201)


async def handle_product_archive(request: web.Request) -> web.Response:
    """POST /api/marketplaces/products/{id}/archive."""
    _telegram_id, failure = _guard(request)
    if failure:
        return failure

    from database.db_marketplaces import archive_product

    try:
        product_id = int(request.match_info["product_id"])
    except (KeyError, ValueError):
        return _error("bad_product_id", 400)
    if not archive_product(product_id):
        return _error("not_found", 404)
    return _json({"ok": True})


async def handle_label_preview(request: web.Request) -> web.Response:
    """POST /api/marketplaces/labels/preview — поля и предупреждения."""
    _telegram_id, failure = _guard(request)
    if failure:
        return failure

    from bot.services.marketplaces.codes import normalize_ean13, parse_gs1
    from bot.services.marketplaces.profiles import validate_profile
    from database.db_marketplaces import get_product

    try:
        data = _read_json(await request.json())
    except ValueError:
        return _error("bad_json", 400)

    profile = data.get("profile") or {}
    problems = validate_profile(profile)
    product = get_product(int(data.get("product_id") or 0)) if data.get("product_id") else None
    if data.get("product_id") and not product:
        return _error("product_not_found", 404)

    fields = {}
    warnings: list[str] = []
    if product:
        fields = {
            "name": product.get("name", ""),
            "manufacturer": product.get("manufacturer", ""),
            "produced_at": product.get("produced_at", ""),
            "barcode": product.get("barcode", ""),
            "gtin": product.get("gtin", ""),
        }
        if not fields["manufacturer"]:
            warnings.append("Не указан изготовитель.")
        if not fields["produced_at"]:
            warnings.append("Не указана дата изготовления.")

        barcode = fields["barcode"]
        if barcode:
            check = normalize_ean13(barcode)
            if not check["valid"]:
                problems.append(check["error"])

        code = product.get("extra", {}).get("code", "") if isinstance(product.get("extra"), dict) else ""
        if code:
            parsed = parse_gs1(code)
            if not parsed:
                problems.append("Код маркировки не распознан.")
            elif not fields["produced_at"] and parsed.get("produced_at"):
                fields["produced_at"] = parsed["produced_at"]

    return _json({
        "fields": fields,
        "problems": problems,
        "warnings": warnings,
        "can_print": not problems,
    })


async def handle_label_pdf(request: web.Request) -> web.Response:
    """POST /api/marketplaces/labels/pdf — PDF этикетки или листа A4."""
    _telegram_id, failure = _guard(request)
    if failure:
        return failure

    if not _rate_limit(request, "labels", 120, 3600):
        return _error("rate_limited", 429)

    from bot.services.marketplaces.pdf import render_label_pdf, render_sheet_a4
    from bot.services.marketplaces.profiles import validate_profile
    from database.db_marketplaces import get_product

    try:
        data = _read_json(await request.json())
    except ValueError:
        return _error("bad_json", 400)

    profile = data.get("profile") or {}
    problems = validate_profile(profile)
    if problems:
        return web.json_response(
            {"error": "profile_not_ready", "problems": problems}, status=400
        )

    product = get_product(int(data.get("product_id") or 0))
    if not product:
        return _error("product_not_found", 404)

    fields = {
        "name": product.get("name", ""),
        "manufacturer": product.get("manufacturer", ""),
        "produced_at": product.get("produced_at", ""),
        "brand": product.get("brand", ""),
        "sku": product.get("sku", ""),
        "size": product.get("size", ""),
        "color": product.get("color", ""),
        "composition": product.get("composition", ""),
        "batch": product.get("batch", ""),
        "expires_at": product.get("expires_at", ""),
        "gtin": product.get("gtin", ""),
    }

    mode = str(data.get("mode") or "label")
    copies = int(data.get("copies") or 1)
    try:
        if mode == "a4":
            pdf_bytes = render_sheet_a4(
                width_mm=float(profile["width_mm"]),
                height_mm=float(profile["height_mm"]),
                fields=fields,
                barcode=product.get("barcode", ""),
                copies=copies,
            )
        else:
            pdf_bytes = render_label_pdf(
                width_mm=float(profile["width_mm"]),
                height_mm=float(profile["height_mm"]),
                fields=fields,
                barcode=product.get("barcode", ""),
                copies=copies,
            )
    except ValueError as error:
        return _error(str(error), 400)

    response = web.Response(
        body=pdf_bytes, content_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="labels.pdf"'},
    )
    response.headers["Cache-Control"] = "no-store"
    return response


async def handle_documents_upload(request: web.Request) -> web.Response:
    """POST /api/marketplaces/documents/upload — исходный PDF/PNG."""
    _telegram_id, failure = _guard(request)
    if failure:
        return failure

    if not _rate_limit(request, "upload", 30, 3600):
        return _error("rate_limited", 429)

    from bot.services.marketplaces.storage import store_document

    try:
        reader = await request.multipart()
    except Exception:
        return _error("bad_form", 400)

    marketplace = ""
    kind = ""
    payload = b""
    filename = ""

    while True:
        part = await reader.next()
        if part is None:
            break
        if part.name == "marketplace":
            marketplace = (await part.text()).strip()
        elif part.name == "kind":
            kind = (await part.text()).strip()
        elif part.name == "file":
            filename = part.filename or "document"
            buffer = io.BytesIO()
            size = 0
            while True:
                chunk = await part.read_chunk(65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > _MAX_UPLOAD_BYTES:
                    return _error("file_too_large", 413)
                buffer.write(chunk)
            payload = buffer.getvalue()

    try:
        info = store_document(
            marketplace=marketplace, kind=kind, filename=filename, data=payload
        )
    except ValueError as error:
        return _error(str(error), 400)
    return _json(info, status=201)


async def handle_document_download(request: web.Request) -> web.Response:
    """GET /api/marketplaces/documents/{id} — исходные байты."""
    _telegram_id, failure = _guard(request)
    if failure:
        return failure

    from bot.services.marketplaces.storage import load_document

    try:
        document_id = int(request.match_info["document_id"])
    except (KeyError, ValueError):
        return _error("bad_document_id", 400)

    try:
        payload, meta = load_document(document_id)
    except ValueError as error:
        return _error(str(error), 404)

    response = web.Response(
        body=payload,
        content_type=meta.get("mime") or "application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{meta.get("filename", "document")}"'
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def register_marketplace_routes(app: web.Application) -> None:
    """Подключает маршруты раздела к приложению."""
    app.router.add_get("/marketplaces", handle_page)
    app.router.add_get("/api/marketplaces/overview", handle_overview)
    app.router.add_get("/api/marketplaces/products", handle_products)
    app.router.add_post("/api/marketplaces/products", handle_products)
    app.router.add_post(
        "/api/marketplaces/products/{product_id}/archive", handle_product_archive
    )
    app.router.add_post("/api/marketplaces/labels/preview", handle_label_preview)
    app.router.add_post("/api/marketplaces/labels/pdf", handle_label_pdf)
    app.router.add_post(
        "/api/marketplaces/documents/upload", handle_documents_upload
    )
    app.router.add_get(
        "/api/marketplaces/documents/{document_id}", handle_document_download
    )
