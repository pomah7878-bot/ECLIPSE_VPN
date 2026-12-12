"""Тесты раздела «Маркетплейсы»."""
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_tmp = tempfile.mkdtemp()
os.environ["ECLIPSE_DB_PATH"] = os.path.join(_tmp, "m.t.db")  # до импорта database.*
# Раздел по умолчанию включён только на главной установке; тестам нужен явный флаг.
os.environ["MARKETPLACES_ENABLED"] = "1"

from database.connection import get_db  # noqa: E402
from database.db_marketplaces import create_marketplace_tables  # noqa: E402
from database.migrations import LATEST_VERSION, get_current_version, run_migrations  # noqa: E402


class MigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_reaches_latest(self):
        self.assertEqual(get_current_version(), LATEST_VERSION)

    def test_tables_created(self):
        with get_db() as conn:
            names = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
        for table in (
            "marketplace_products",
            "marketplace_product_links",
            "marketplace_connections",
            "marketplace_label_profiles",
            "marketplace_documents",
            "marketplace_jobs",
        ):
            self.assertIn(table, names)

    def test_create_tables_idempotent(self):
        with get_db() as conn:
            create_marketplace_tables(conn)
            create_marketplace_tables(conn)


class ProductTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run_migrations()

    def test_name_required(self):
        from database.db_marketplaces import create_product
        with self.assertRaises(ValueError):
            create_product(name="   ")

    def test_leading_zeros_kept(self):
        from database.db_marketplaces import create_product, get_product
        pid = create_product(
            name="Куртка", manufacturer="Фабрика", produced_at="2026-01-15",
            gtin="04601234567890", barcode="0012345678905",
        )
        row = get_product(pid)
        self.assertEqual(row["gtin"], "04601234567890")
        self.assertEqual(row["barcode"], "0012345678905")
        self.assertEqual(row["manufacturer"], "Фабрика")
        self.assertEqual(row["produced_at"], "2026-01-15")

    def test_search_by_fields(self):
        from database.db_marketplaces import create_product, list_products
        create_product(name="Кроссовки Бег", sku="SKU-77", barcode="4601234567890")
        for query in ("Бег", "SKU-77", "4601234567890"):
            found = list_products(query=query)
            self.assertTrue(found, f"не найдено по {query}")
            self.assertEqual(found[0]["name"], "Кроссовки Бег")

    def test_archive_hides_product(self):
        from database.db_marketplaces import archive_product, create_product, list_products
        pid = create_product(name="Архивный товар")
        self.assertTrue(archive_product(pid))
        self.assertFalse(list_products(query="Архивный товар"))
        self.assertTrue(list_products(query="Архивный товар", include_archived=True))

    def test_update_rejects_empty_name(self):
        from database.db_marketplaces import create_product, update_product
        pid = create_product(name="Шапка")
        with self.assertRaises(ValueError):
            update_product(pid, name="")
        self.assertTrue(update_product(pid, color="синий"))
        self.assertFalse(update_product(pid))

    def test_link_product_is_idempotent(self):
        from database.db_marketplaces import create_product, link_product, list_links
        pid = create_product(name="Товар для привязки")
        first = link_product(pid, "ozon", "ext-1", "sku-1")
        second = link_product(pid, "ozon", "ext-1", "sku-2")
        self.assertEqual(first, second)
        links = list_links(pid)
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]["external_sku"], "sku-2")

    def test_filter_by_marketplace(self):
        from database.db_marketplaces import create_product, link_product, list_products
        marked = create_product(name="Только на Ozon")
        link_product(marked, "ozon", "ext-filter-1")
        create_product(name="Без площадки")
        rows = list_products(marketplace="ozon")
        self.assertEqual([r["id"] for r in rows], [marked])


class CodeTests(unittest.TestCase):
    def test_ean13_check_digit(self):
        from bot.services.marketplaces.codes import ean13_check_digit
        self.assertEqual(ean13_check_digit("460123456789"), 3)
        self.assertEqual(ean13_check_digit("400638133393"), 1)

    def test_ean13_completes_12_digits(self):
        from bot.services.marketplaces.codes import normalize_ean13
        result = normalize_ean13("460123456789", complete=True)
        self.assertTrue(result["valid"])
        self.assertTrue(result["completed"])
        self.assertEqual(result["digits"], "4601234567893")

    def test_ean13_incomplete_without_flag(self):
        from bot.services.marketplaces.codes import normalize_ean13
        result = normalize_ean13("460123456789")
        self.assertFalse(result["valid"])
        self.assertEqual(result["length"], 12)

    def test_ean13_bad_check_digit(self):
        from bot.services.marketplaces.codes import normalize_ean13
        result = normalize_ean13("4601234567899")
        self.assertFalse(result["valid"])
        self.assertIn("3", result["error"])

    def test_ean13_rejects_letters_and_inner_spaces(self):
        from bot.services.marketplaces.codes import normalize_ean13
        self.assertFalse(normalize_ean13("46012345ABC90")["valid"])
        self.assertFalse(normalize_ean13("460 123456789")["valid"])
        self.assertFalse(normalize_ean13("")["valid"])

    def test_parse_gs1_bracketed(self):
        from bot.services.marketplaces.codes import parse_gs1
        code = "(01)04601234567890(21)ABC123(11)260115(17)270115"
        parsed = parse_gs1(code)
        self.assertEqual(parsed["gtin"], "04601234567890")
        self.assertEqual(parsed["serial"], "ABC123")
        self.assertEqual(parsed["produced_at"], "260115")
        self.assertEqual(parsed["expires_at"], "270115")

    def test_parse_gs1_separators(self):
        from bot.services.marketplaces.codes import parse_gs1
        code = "010460123456789021SER999" + "\x1d" + "93XYZ"
        parsed = parse_gs1(code)
        self.assertEqual(parsed["gtin"], "04601234567890")
        self.assertEqual(parsed["serial"], "SER999")
        self.assertEqual(parsed["ai"]["93"], "XYZ")
        self.assertEqual(parsed["produced_at"], "")

    def test_parse_gs1_rejects_garbage(self):
        from bot.services.marketplaces.codes import parse_gs1
        self.assertIsNone(parse_gs1("просто текст"))
        self.assertIsNone(parse_gs1(""))
        self.assertIsNone(parse_gs1("010460123456789"))  # короткий GTIN

    def test_human_readable(self):
        from bot.services.marketplaces.codes import build_human_readable
        code = "(01)04601234567890(21)ABC123(11)260115"
        text = build_human_readable(code)
        self.assertIn("(01)04601234567890", text)
        self.assertIn("(21)ABC123", text)
        self.assertIn("(11)260115", text)


def _valid_profile(**overrides):
    base = {
        "id": "test",
        "marketplace": "ozon",
        "kind": "product",
        "name": "Тестовая этикетка",
        "version": 1,
        "width_mm": 58.0,
        "height_mm": 40.0,
        "orientation": "portrait",
        "source_url": "https://example.com/label",
        "verified_at": "2026-11-24",
        "requires_check": False,
        "required_fields": ["name", "barcode"],
    }
    base.update(overrides)
    return base


class ProfileTests(unittest.TestCase):
    def test_valid_profile_has_no_problems(self):
        from bot.services.marketplaces.profiles import validate_profile
        self.assertEqual(validate_profile(_valid_profile()), [])

    def test_missing_source_is_rejected(self):
        from bot.services.marketplaces.profiles import validate_profile
        problems = validate_profile(_valid_profile(source_url=""))
        self.assertTrue(any("источник" in p for p in problems))

    def test_missing_verified_date_is_rejected(self):
        from bot.services.marketplaces.profiles import validate_profile
        problems = validate_profile(_valid_profile(verified_at=None))
        self.assertTrue(any("дату проверки" in p for p in problems))

    def test_unchecked_profile_cannot_be_used(self):
        from bot.services.marketplaces.profiles import validate_profile
        problems = validate_profile(_valid_profile(requires_check=True))
        self.assertTrue(any("не подтверждён" in p for p in problems))

    def test_bad_dimensions_and_orientation(self):
        from bot.services.marketplaces.profiles import validate_profile
        problems = validate_profile(_valid_profile(width_mm=0, orientation="diagonal"))
        self.assertTrue(any("больше нуля" in p for p in problems))
        self.assertTrue(any("Ориентация" in p for p in problems))

    def test_unknown_field_and_kind(self):
        from bot.services.marketplaces.profiles import validate_profile
        problems = validate_profile(
            _valid_profile(required_fields=["name", "secret"], kind="poster")
        )
        self.assertTrue(any("Неизвестные обязательные поля" in p for p in problems))
        self.assertTrue(any("Тип документа" in p for p in problems))

    def test_no_verified_profiles_until_checked(self):
        from bot.services.marketplaces.profiles import builtin_profiles
        self.assertEqual(builtin_profiles(), [])

    def test_profile_requirements_filters_unknown(self):
        from bot.services.marketplaces.profiles import profile_requirements
        self.assertEqual(
            profile_requirements(_valid_profile(required_fields=["name", "unknown_field"])),
            {"name"},
        )


class PdfTests(unittest.TestCase):
    def _fields(self):
        return {
            "name": "Куртка зимняя",
            "manufacturer": "Фабрика №1",
            "produced_at": "2026-01-15",
            "barcode": "4601234567893",
        }

    def test_label_page_size_is_exact(self):
        from bot.services.marketplaces.pdf import pdf_page_sizes, render_label_pdf
        data = render_label_pdf(width_mm=58, height_mm=40, fields=self._fields())
        (width, height), = pdf_page_sizes(data)
        self.assertAlmostEqual(width, 58 * 2.834645, delta=0.6)
        self.assertAlmostEqual(height, 40 * 2.834645, delta=0.6)

    def test_shipping_label_size(self):
        from bot.services.marketplaces.pdf import pdf_page_sizes, render_label_pdf
        data = render_label_pdf(width_mm=75, height_mm=120, fields=self._fields())
        (width, height), = pdf_page_sizes(data)
        self.assertAlmostEqual(width, 75 * 2.834645, delta=0.6)
        self.assertAlmostEqual(height, 120 * 2.834645, delta=0.6)

    def test_copies_count(self):
        from bot.services.marketplaces.pdf import pdf_page_sizes, render_label_pdf
        data = render_label_pdf(width_mm=58, height_mm=40, fields=self._fields(), copies=3)
        self.assertEqual(len(pdf_page_sizes(data)), 3)

    def test_copies_zero_rejected(self):
        from bot.services.marketplaces.pdf import render_label_pdf
        with self.assertRaises(ValueError):
            render_label_pdf(width_mm=58, height_mm=40, fields=self._fields(), copies=0)

    def test_text_present_in_pdf(self):
        from pypdf import PdfReader
        import io
        from bot.services.marketplaces.pdf import render_label_pdf
        data = render_label_pdf(width_mm=75, height_mm=120, fields=self._fields())
        text = PdfReader(io.BytesIO(data)).pages[0].extract_text()
        self.assertIn("Изготовитель", text.replace("\n", " "))
        self.assertIn("Дата изготовления", text.replace("\n", " "))

    def test_overflow_raises(self):
        from bot.services.marketplaces.pdf import render_label_pdf
        fields = {f"name": "Очень длинное наименование изделия " * 30}
        with self.assertRaises(ValueError):
            render_label_pdf(width_mm=20, height_mm=15, fields=fields)

    def test_invalid_barcode_rejected(self):
        from bot.services.marketplaces.pdf import render_label_pdf
        with self.assertRaises(ValueError):
            render_label_pdf(
                width_mm=58, height_mm=40, fields={"name": "Товар"}, barcode="123"
            )

    def test_a4_sheet_contains_all_copies(self):
        from bot.services.marketplaces.pdf import pdf_page_sizes, render_sheet_a4
        data = render_sheet_a4(width_mm=58, height_mm=40, fields=self._fields(), copies=10)
        sizes = pdf_page_sizes(data)
        self.assertGreaterEqual(len(sizes), 1)
        for width, height in sizes:
            self.assertAlmostEqual(width, 210 * 2.834645, delta=0.6)
            self.assertAlmostEqual(height, 297 * 2.834645, delta=0.6)

    def test_a4_rejects_too_large_label(self):
        from bot.services.marketplaces.pdf import render_sheet_a4
        with self.assertRaises(ValueError):
            render_sheet_a4(width_mm=250, height_mm=40, fields=self._fields())


_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xff\xff?"
    b"\x00\x05\xfe\x02\xfe\xa75\x81\x84\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _small_pdf() -> bytes:
    from bot.services.marketplaces.pdf import render_label_pdf
    return render_label_pdf(width_mm=58, height_mm=40, fields={"name": "Товар"})


class StorageTests(unittest.TestCase):
    def test_store_and_load_pdf(self):
        from bot.services.marketplaces.storage import load_document, store_document
        data = _small_pdf()
        info = store_document(
            marketplace="wildberries", kind="shipping",
            filename="../../злой путь.pdf", data=data,
        )
        self.assertEqual(info["mime"], "application/pdf")
        self.assertNotIn("/", info["filename"])
        payload, meta = load_document(info["id"])
        self.assertEqual(payload, data)
        self.assertEqual(meta["sha256"], info["sha256"])

    def test_png_accepted(self):
        from bot.services.marketplaces.storage import store_document
        info = store_document(
            marketplace="ozon", kind="product", filename="label.png", data=_PNG_BYTES
        )
        self.assertEqual(info["mime"], "image/png")

    def test_fake_pdf_rejected(self):
        from bot.services.marketplaces.storage import store_document
        with self.assertRaises(ValueError):
            store_document(
                marketplace="ozon", kind="product", filename="fake.pdf",
                data=b"not a real pdf at all",
            )

    def test_unknown_extension_rejected(self):
        from bot.services.marketplaces.storage import store_document
        with self.assertRaises(ValueError):
            store_document(
                marketplace="ozon", kind="product", filename="notes.txt",
                data=b"plain text",
            )

    def test_empty_and_unknown_kind_rejected(self):
        from bot.services.marketplaces.storage import store_document
        with self.assertRaises(ValueError):
            store_document(marketplace="ozon", kind="product", filename="a.pdf", data=b"")
        with self.assertRaises(ValueError):
            store_document(
                marketplace="ozon", kind="poster", filename="a.pdf", data=_small_pdf()
            )
        with self.assertRaises(ValueError):
            store_document(
                marketplace="unknown", kind="product", filename="a.pdf", data=_small_pdf()
            )

    def test_same_bytes_same_hash(self):
        from bot.services.marketplaces.storage import store_document
        data = _small_pdf()
        first = store_document(marketplace="ozon", kind="product", filename="a.pdf", data=data)
        second = store_document(marketplace="ozon", kind="product", filename="b.pdf", data=data)
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertNotEqual(first["id"], second["id"])

    def test_tampered_file_detected(self):
        from bot.services.marketplaces import storage
        info = storage.store_document(
            marketplace="ozon", kind="product", filename="a.pdf", data=_small_pdf()
        )
        target = storage._DOCUMENTS_DIR / f"{info['id']}.bin"
        target.write_bytes(b"%PDF-1.4 replaced")
        with self.assertRaises(ValueError):
            storage.load_document(info["id"])


class AccessTests(unittest.IsolatedAsyncioTestCase):
    """Проверка доступа: аноним, покупатель, администратор."""

    ADMIN_ID = 4242

    @classmethod
    def setUpClass(cls):
        run_migrations()
        # Реальный server.py импортирует много настроек, поэтому берём
        # шаблон config.py.example, а не урезанную заглушку.
        import pathlib
        import types

        example = pathlib.Path(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        ) / "config.py.example"
        namespace = {"os": os, "__name__": "config"}
        exec(compile(example.read_text(encoding="utf-8"), str(example), "exec"), namespace)
        module = types.ModuleType("config")
        for key, value in namespace.items():
            if key.isupper():
                setattr(module, key, value)
        module.BOT_TOKEN = "123456:TEST_TOKEN"
        module.ADMIN_IDS = [cls.ADMIN_ID]
        sys.modules["config"] = module

        import bot.utils.admin as admin_module
        admin_module.ADMIN_IDS = [cls.ADMIN_ID]

    def _patch(self, telegram_id):
        import bot.webapp.server as server_module
        original = server_module._get_telegram_id

        def _fake_request_user(request):
            return telegram_id

        server_module._get_telegram_id = _fake_request_user
        self.addCleanup(setattr, server_module, "_get_telegram_id", original)

    async def _client(self, *, telegram_id=None):
        import aiohttp
        from aiohttp.test_utils import TestClient, TestServer
        from bot.webapp import marketplaces as mp

        self._patch(telegram_id)
        app = aiohttp.web.Application()
        mp.register_marketplace_routes(app)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addCleanup(client.close)
        return client

    async def test_anonymous_gets_401(self):
        client = await self._client(telegram_id=None)
        response = await client.get("/api/marketplaces/overview")
        self.assertEqual(response.status, 401)
        await response.release()

    async def test_customer_gets_403(self):
        client = await self._client(telegram_id=777)
        response = await client.get("/api/marketplaces/overview")
        self.assertEqual(response.status, 403)
        await response.release()

    async def test_admin_gets_200(self):
        client = await self._client(telegram_id=4242)
        response = await client.get("/api/marketplaces/overview")
        self.assertEqual(response.status, 200)
        payload = await response.json()
        self.assertEqual(len(payload["markets"]), 3)
        self.assertEqual(payload["profiles"], [])

    async def test_post_without_marker_is_rejected(self):
        client = await self._client(telegram_id=4242)
        response = await client.post(
            "/api/marketplaces/products",
            data=json.dumps({"name": "Товар"}),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(response.status, 403)
        await response.release()

    async def test_post_with_marker_creates_product(self):
        client = await self._client(telegram_id=4242)
        response = await client.post(
            "/api/marketplaces/products",
            data=json.dumps({"name": "Товар из API", "manufacturer": "Фабрика"}),
            headers={
                "Content-Type": "application/json",
                "X-Requested-With": "marketplaces",
            },
        )
        self.assertEqual(response.status, 201)
        payload = await response.json()
        self.assertIn("id", payload)


if __name__ == "__main__":
    unittest.main()


class PageTemplateTests(unittest.IsolatedAsyncioTestCase):
    """Страница раздела должна отдавать готовый HTML, а не 404."""

    async def test_page_renders_existing_template(self):
        from unittest.mock import patch

        from aiohttp.test_utils import make_mocked_request

        from bot.webapp import marketplaces as mp

        request = make_mocked_request("GET", "/marketplaces")
        with patch.object(mp, "_check_admin", return_value=1), patch.object(
            mp, "_feature_enabled", return_value=True
        ):
            response = await mp.handle_page(request)

        self.assertEqual(response.status, 200)
        self.assertIn("text/html", response.content_type)
        self.assertNotIn("{{brand}}", response.text)
        self.assertIn("/api/marketplaces/overview", response.text)

    async def test_page_hidden_when_feature_disabled(self):
        """На клиентской установке раздел не должен выдавать себя."""
        from unittest.mock import patch

        from aiohttp.test_utils import make_mocked_request

        from bot.webapp import marketplaces as mp

        request = make_mocked_request("GET", "/marketplaces")
        with patch.object(mp, "_check_admin", return_value=1), patch.object(
            mp, "_feature_enabled", return_value=False
        ):
            response = await mp.handle_page(request)
        self.assertEqual(response.status, 404)

    def test_feature_flag_values(self):
        from unittest.mock import patch

        from bot.webapp import marketplaces as mp

        for value in ("1", "true", "YES", "on"):
            with patch.dict(os.environ, {"MARKETPLACES_ENABLED": value}):
                self.assertTrue(mp._feature_enabled(), value)
        for value in ("0", "false", "no", "off"):
            with patch.dict(os.environ, {"MARKETPLACES_ENABLED": value}):
                self.assertFalse(mp._feature_enabled(), value)

    def test_every_referenced_template_exists(self):
        """Ни один шаблон, который просит код, не должен отсутствовать."""
        import re

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        templates = os.path.join(root, "bot", "webapp", "templates")
        have = set(os.listdir(templates))
        referenced = set()
        for base, _dirs, files in os.walk(os.path.join(root, "bot")):
            for name in files:
                if not name.endswith(".py"):
                    continue
                source = io.open(
                    os.path.join(base, name), encoding="utf-8", errors="ignore"
                ).read()
                for line in source.splitlines():
                    # только строки, где шаблон собирается по имени,
                    # а не упоминается в тексте или документации
                    if "templates" not in line and "TEMPLATE" not in line:
                        continue
                    referenced.update(re.findall(r"([A-Za-z0-9_\-]+\.html)", line))
        self.assertTrue(referenced, "не найдено ни одной ссылки на шаблон")
        self.assertEqual(sorted(referenced - have), [])
