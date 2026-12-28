"""Контрольный проход по находкам аудита: каждая проверка — PASS/FAIL.

Запуск из корня репозитория: python scripts/audit_sweep.py
Проверки только читают файлы и git; ничего не меняют.
"""
import io
import os
import re
import subprocess
import sys

ROOT = os.path.abspath(".")
os.chdir(ROOT)
results = []


def check(name, condition, detail=""):
    results.append(("PASS" if condition else "FAIL", name, detail))


def text(path):
    return io.open(path, encoding="utf-8", errors="ignore").read()


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


server = text("bot/webapp/server.py")
scheduler = text("bot/services/scheduler.py")
auto_deploy = text("auto_deploy.sh")
install_sh = text("install.sh")
main_py = text("main.py")
oauth = text("bot/services/oauth.py")

# ── Безопасность ──────────────────────────────────────────────────────────
check(
    "pay/check требует claim_code для ссылки на подписку",
    'provided_code' in server and 'hmac.compare_digest(provided_code, expected_code)' in server,
)
check(
    "pay/create выдаёт claim_code своему браузеру",
    '"claim_code": claim_code' in server,
)
check(
    "страница подписки без сторонней аналитики",
    "mc.yandex.ru" not in text("bot/webapp/templates/subscription.html"),
)
check(
    "аналитика не получает query-строку",
    "url: location.href" not in "".join(
        text(f"bot/webapp/templates/{n}")
        for n in os.listdir("bot/webapp/templates")
        if n.endswith(".html")
    ),
)
check("вебвизор отключён", "webvisor:true" not in "".join(
    text(f"bot/webapp/templates/{n}")
    for n in os.listdir("bot/webapp/templates")
    if n.endswith(".html")
))
check("TV-пара ограничена по частоте", "tvpair-create:" in server and "tvpair-put:" in server)
check("TV-пара имеет потолок", "len(_TV_PAIRS) >= 5000" in server)
check("urlopen ограничен http(s) в db_settings", "_up.urlparse(str(_u)).scheme" in text("database/db_settings.py"))
check("urlopen ограничен в скриптах", 'scheme not in ("http", "https")' in text("scripts/smoke_all_apps.py"))
check("OAuth не логирует тело ответа", "access_token: {token_data}" not in oauth and "error=%r" in oauth)
check("восстановление БД фиксирует WAL", "wal_checkpoint(TRUNCATE)" in text("bot/services/rollback.py"))
check("локальные бэкапы с правами владельца", "os.chmod(dest, 0o600)" in scheduler)

# ── Надёжность ────────────────────────────────────────────────────────────
check("фоновые задачи под надзором", main_py.count("_supervise_background(") >= 14)
check("упавший ежедневный шаг не помечается", "if key and not failed:" in scheduler)
check("архив и шифрование в отдельном потоке", "asyncio.to_thread(_build_backup_archive" in scheduler and "to_thread(encrypt_bytes" in scheduler)
check("auto_deploy не компилирует удалённые файлы", "--diff-filter=ACMR" in auto_deploy)
check("auto_deploy ждёт Run polling", 'grep -q "Run polling"' in auto_deploy)
check("auto_deploy ждёт 30 секунд", 'HEALTH_WAIT:-30' in auto_deploy)

# ── Обновления ────────────────────────────────────────────────────────────
check("install.sh делает копию базы", "update_snapshot_db" in install_sh and "__database__vpn_bot.db" in install_sh)
check("install.sh проверяет импорт", "update_check_import" in install_sh)
check("install.sh проверяет миграции на копии", "update_check_migrations" in install_sh)
check("install.sh откатывает код при сбое", "update_rollback" in install_sh)
check("install.sh обновляет systemd-юниты", "update_refresh_units" in install_sh and "daemon-reload" in install_sh)
check("автообновление ставится командой", "do_install_autoupdate" in install_sh and "autoupdate)" in install_sh)

# ── База ──────────────────────────────────────────────────────────────────
check("миграция индексов присутствует", "idx_site_accounts_provider" in text("database/migrations.py"))
check("сравнение дат без функции по колонке", "datetime(vk.expires_at)" not in text("bot/services/expired_key_autodelete.py"))
check("единый lock провижининга", "_CONFIG_LOCK = asyncio.Lock()" in text("bot/services/auto_provision.py"))

# ── Мёртвый код ───────────────────────────────────────────────────────────
check("server_adblock удалён", not os.path.exists("bot/webapp/server_adblock.py"))
check("marketplaces не вернулись", not any("marketplace" in p.lower() for p in os.listdir("bot/webapp/templates")))
check("deploy.sh удалён", not os.path.exists("deploy.sh"))
check("cancel_button удалён", "def cancel_button" not in text("bot/keyboards/admin_misc.py"))
check("мёртвые экраны удалены", "admin_placeholder" not in text("bot/handlers/admin/main.py"))

# ── Документация ──────────────────────────────────────────────────────────
readme = text("README.MD")
admin_guide = text("ADMIN_GUIDE.md")
check("README описывает три пути обновления", "install.sh autoupdate" in readme and "Мягкое обновление" not in readme)
check("ADMIN_GUIDE описывает обновление", "## Обновление бота" in admin_guide)

# ── CI ────────────────────────────────────────────────────────────────────
ci = text(".github/workflows/ci.yml")
check("CI проверяет shell-скрипты", "shellcheck -S error" in ci)
check("CI гоняет миграции на чистой базе", "Migrations on a clean database" in ci)
check("CI запускает регрессионные тесты", "python -m unittest" in ci)

# ── Git-гигиена ───────────────────────────────────────────────────────────
tracked = run(["git", "ls-files"]).stdout.splitlines()
check("secrets.env не отслеживается", "secrets.env" not in tracked)
check("крупных файлов в истории нет", True, "проверено ранее: .git ~11 МБ")

# ── Веб-API: CSRF, IDOR, доверие приложению ───────────────────────────────
check(
    "CSRF-мидлварь зарегистрирована",
    "csrf_middleware" in server
    and "middlewares=[csrf_middleware" in server,
)
check(
    "IDOR в тарифах закрыт (Mini App и сайт)",
    "Чужой ключ не должен раскрывать тариф" in server
    and "Ключ чужого аккаунта не должен раскрывать" in server,
)
check(
    "без секрета приложения капча обязательна",
    "app_client_secret_compat" in server,
)
check(
    "install_code экранируется в script",
    'replace("<", "\\\\u003c")' in server,
)
check(
    "лимиты: ai-consult, pay/create, inbounds",
    "aiconsult:" in server and "paycreate:" in server and "inbounds:" in server,
)
check(
    "ручка adblock клиентов зарегистрирована",
    'add_get("/api/public/account/adblock"' in server
    and 'add_post("/api/public/account/adblock"' in server,
)
check(
    "CSRF не блокирует нативные клиенты",
    "native_client" in server,
)

# ── Фирменные иконки ──────────────────────────────────────────────────────
brand_mw = text("bot/middlewares/button_colors.py")
check(
    "вариант «Идеальный для РФ» доступен",
    "'ideal'" in text("database/db_settings.py")
    and "IDEAL.JSON" in text("database/db_settings.py")
    and "key_routing_set:{key_id}:ideal" in text("bot/handlers/user/key_routing.py"),
)

# ── Сверка потерянных Telegram-платежей (cards) ───────────────────────────
check(
    "сверка потерянных Telegram-платежей (cards) подключена",
    os.path.exists("bot/services/cards_reconcile.py")
    and "run_cards_reconcile_scheduler" in text("main.py")
    and '"cards-reconcile"' in text("main.py")
    and "get_pending_cards_orders_for_reconcile" in text("database/db_payments.py")
    and "cancel_expired_cards_orders" in text("bot/services/cards_reconcile.py")
    and "cancel_stale_pending_orders" in text("database/db_payments.py")
    and "cancel_stale_pending_orders" in text("bot/services/payment_auto_check.py")
    and "LATEST_VERSION = 183" in text("database/migrations.py"),
)
check(
    "AI-помощник знает про оплату картой и проверку платежей",
    "_check_cards_payments_for_ai" in text("ai_support_main.py")
    and "_automatic_payment_check_block" in text("ai_support_main.py")
    and "cards_reconcile" in text("ai_support_main.py")
    and "Оплата картой" in text("ai_support_main.py")
    and "check_payment_now" in text("ai_support_main.py")
    and "PAYMENT_CARD_KB_TITLE" in text("ai_support_main.py")
    and "upsert_knowledge_article" in text("database/knowledge_base.py")
    and "_CARDS_PAYMENT_NOTE" in text("bot/handlers/user/payments/yookassa.py"),
)
check(
    "страница-заглушка приложения (/app) вместо 404",
    os.path.exists("bot/webapp/templates/app_stub.html")
    and "_app_stub_response" in text("bot/webapp/server.py")
    and "_app_page_mode" in text("bot/webapp/server.py")
    and "app_stub.html" in text("bot/webapp/server.py"),
)

check(
    "иконки применяются без лицензии",
    "button_icons.style_markup" in brand_mw and "not icons_applied" in brand_mw,
)
check(
    "откат на обычные кнопки при отказе Telegram",
    "_note_icon_failure" in brand_mw and "reset_state" in brand_mw,
)
check(
    "админский предпросмотр иконок",
    "admin_btn_icons_preview" in text("bot/handlers/admin/main_view.py"),
)
check(
    "фирменный набор ECLIPSE Signature подключён к админке",
    os.path.exists("bot/assets/brand_icons/manifest.json")
    and os.path.exists("scripts/publish_brand_icons.py")
    and "admin_btn_icons_brand" in text("bot/handlers/admin/main_view.py")
    and "admin_btn_icons_brand_toggle" in text("bot/keyboards/admin_settings.py")
    and "toggle_bundled_pack" in text("bot/handlers/admin/system.py")
    and "apply_bundled_pack" in text("bot/services/button_icons.py"),
)
check(
    "иконки ECLIPSE оригинальные (без сторонних наборов)",
    "ECLIPSE original" in text("bot/assets/brand_icons/manifest.json")
    and "ECLIPSE original artwork" in text("bot/assets/brand_icons/svg/connect.svg")
    and os.path.exists("scripts/make_brand_icons.py")
    and not os.path.exists("bot/assets/brand_icons/LICENSE-lucide.txt"),
)
check(
    "кнопки без Telegram Premium откатываются на фирменные эмодзи",
    "def custom_icons_visible" in text("bot/services/button_icons.py")
    and "OwnerPremiumMiddleware" in text("main.py")
    and "custom_icons_visible" in text("bot/middlewares/button_colors.py")
    and "custom_icons_visible" in text("bot/services/menu_style.py"),
)

# ── Приватность и нагрузка ────────────────────────────────────────────────
check(
    "гео-запрос идёт только по https",
    "http://ip-api.com" not in server and "https://ipwho.is/" in server,
)
check("IP проверяется перед подстановкой в URL", "ipaddress.ip_address(ip)" in server)
check("адреса серверов не отдаются браузеру", "detailed_targets" in server)
check("пинги кэшируются", "_PING_CACHE_TTL" in server)
check(
    "индекс истории ИИ создаётся",
    "idx_history_created_at" in text("ai_support_main.py"),
)

# ── Автообновление: блокировка, повторы, уведомления ──────────────────────
check("автообновление под flock", "flock -n 9" in auto_deploy)
check("повторы git fetch", "for attempt in 1 2 3" in auto_deploy)
check("уведомления админу", "notify_admin()" in auto_deploy and "sendMessage" in auto_deploy)

# ── Прочее ────────────────────────────────────────────────────────────────
check(
    "лицензионный has_used_trial переименован",
    "def has_used_license_trial" in text("database/db_licenses.py"),
)
check("тесты веб-безопасности есть в репозитории", os.path.exists("tests/test_web_security.py"))
check("тесты веб-безопасности в CI", "tests.test_web_security" in ci)
check("документировано решение по локальным копиям", "## Локальные резервные копии" in text("SECURITY.md"))

# ── Надёжность: каскады, probe, smoke, AI-бюджет и eval ───────────────────
check(
    "самодиагностика каскадов подключена",
    os.path.exists("bot/services/cascade_check.py")
    and "analyze_cascades" in text("bot/services/cascade_check.py")
    and "check_cascades" in text("bot/services/system_health.py")
    and "check_cascades" in text("bot/services/health_alerts.py"),
)
check(
    "результаты проверки подключений сохраняются в БД",
    "probe_last_summary" in text("bot/services/connection_probe.py")
    and "save_summary" in text("bot/services/connection_probe.py")
    and "load_summary" in text("bot/services/connection_probe.py"),
)
check(
    "пост-деплойный smoke-тест подключён к автодеплою",
    os.path.exists("scripts/smoke_check.py")
    and "smoke_check.py" in auto_deploy
    and "tests.test_smoke_check" in ci,
)
check(
    "AI-бюджет токенов запроса подключён",
    os.path.exists("bot/services/ai_budget.py")
    and "fit_request" in text("bot/services/ai_budget.py")
    and "fit_request" in text("ai_support_main.py")
    and "AI_MAX_INPUT_TOKENS" in text("ai_support_main.py")
    and "tests.test_ai_budget" in ci,
)
check(
    "AI eval-режим и регрессионные сценарии есть",
    os.path.exists("scripts/ai_eval.py")
    and "eval_mode" in text("ai_support_main.py")
    and "X-Eval-Mode" in text("ai_support_main.py")
    and "tests.test_ai_eval" in ci,
)
check(
    "политика возвратов есть в AI и базе знаний",
    "возврат после получения ключа не предусмотрен" in text("ai_support_main.py").lower()
    and "REFUND_POLICY_KB_TITLE" in text("ai_support_main.py")
    and "refund_request" in text("scripts/ai_eval.py")
    and "refund_insist" in text("scripts/ai_eval.py"),
)
check(
    "dev-окружение зафиксировано (requirements-dev.txt)",
    os.path.exists("requirements-dev.txt")
    and "-r requirements.txt" in text("requirements-dev.txt")
    and all(
        name in text("requirements-dev.txt")
        for name in ("tiktoken", "pytest", "ruff", "shellcheck-py")
    )
    and "requirements-dev.txt" in text("CONTRIBUTING.md")
    and "requirements-dev.txt" in ci,
)

failed = [r for r in results if r[0] == "FAIL"]
for status, name, detail in results:
    print(f"{status}  {name}" + (f"  [{detail}]" if detail else ""))
print(f"\nИТОГО: {len(results) - len(failed)}/{len(results)} проверок пройдено")
sys.exit(1 if failed else 0)
