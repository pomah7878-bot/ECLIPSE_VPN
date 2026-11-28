"""
Письма с кодом входа в личный кабинет сайта и приложения.

Настройки берутся из админки бота (таблица settings) и, если поле там пустое,
из переменных окружения (secrets.env):
  SMTP_HOST, SMTP_USER, SMTP_PASSWORD, SMTP_FROM
  SMTP_PORT — необязательно: 465 (SSL, по умолчанию) или 587 (STARTTLS)
Если не хватает хоть одного обязательного поля — вход по Email выключен.

Письма уходят двумя версиями: обычный текст и HTML в фирменном стиле
(тёмная карточка, золотая линия, крупный код). HTML — таблицами и
inline-стилями: так его одинаково показывают Gmail, Mail.ru, Outlook и
Apple Mail, которые вырезают <style> и не умеют flex/grid.
"""
import html
import os
import re
import smtplib
import ssl
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from string import Template
from typing import Dict, Optional
from urllib.parse import urlparse

_SMTP_TIMEOUT_SECONDS = 15
# Только ASCII: smtplib не отправит на адрес с кириллицей без SMTPUTF8
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]{1,64}@(?:[A-Za-z0-9-]+\.)+[A-Za-z0-9-]{2,}")

# поле в админке → (ключ настройки, переменная окружения)
SMTP_FIELDS = (
    ("host", "smtp_host", "SMTP_HOST"),
    ("port", "smtp_port", "SMTP_PORT"),
    ("user", "smtp_user", "SMTP_USER"),
    ("password", "smtp_password", "SMTP_PASSWORD"),
    ("from", "smtp_from", "SMTP_FROM"),
)

REQUIRED_FIELDS = ("host", "user", "password", "from")

# Фирменные цвета кабинета (classic): тёмный фон, золото, тёплый белый.
_C_VOID = "#0A0A10"
_C_PANEL = "#14151D"
_C_CODE_BG = "#0B0C12"
_C_HAIRLINE = "#24252F"
_C_HAIRLINE_SOFT = "#23242F"
_C_GOLD = "#D9AE6C"
_C_GOLD_BRIGHT = "#F2C879"
_C_INK = "#F4F1E9"
_C_MIST = "#8B90A0"
_C_MIST_DIM = "#5A5E6C"
_C_FOOTER = "#4E5260"

_FONT_TEXT = "'Manrope','Segoe UI',Arial,Helvetica,sans-serif"
_FONT_DISPLAY = "'Space Grotesk','Segoe UI',Arial,Helvetica,sans-serif"
_FONT_MONO = "'JetBrains Mono',Consolas,'Courier New',monospace"


def normalize_email(raw) -> Optional[str]:
    """Адрес в нижнем регистре или None, если это не похоже на email."""
    if not isinstance(raw, str):
        return None
    email = raw.strip().lower()
    return email if len(email) <= 254 and _EMAIL_RE.fullmatch(email) else None


def smtp_config() -> Dict[str, str]:
    """Действующие настройки SMTP: значение из админки важнее secrets.env.

    Отдельное поле можно оставить пустым — тогда возьмётся переменная
    окружения: админ может, например, поменять только пароль.
    """
    from database.db_settings import get_setting

    cfg: Dict[str, str] = {}
    for field, key, env_name in SMTP_FIELDS:
        value = ""
        try:
            value = str(get_setting(key, "") or "").strip()
        except Exception:  # noqa: BLE001 — до миграций settings может ещё не быть
            value = ""
        if not value:
            value = (os.getenv(env_name, "") or "").strip()
        cfg[field] = value
    return cfg


def is_email_configured() -> bool:
    cfg = smtp_config()
    return all(cfg.get(field) for field in REQUIRED_FIELDS)


# ==================== HTML-письмо ====================

_EMAIL_TEMPLATE = Template("""<!DOCTYPE html>
<html lang="ru" dir="ltr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="x-apple-disable-message-reformatting">
<meta name="color-scheme" content="dark light">
<meta name="supported-color-schemes" content="dark light">
<title>$subject</title>
<style>
  @media only screen and (max-width:480px) {
    .wrap { padding:20px 10px !important; }
    .card { padding:24px 20px !important; }
    .code { font-size:28px !important; letter-spacing:7px !important; padding-left:7px !important; }
  }
</style>
</head>
<body style="margin:0;padding:0;width:100%;background-color:$void;-webkit-text-size-adjust:100%;-ms-text-size-adjust:100%;">
<div style="display:none;max-height:0;max-width:0;overflow:hidden;opacity:0;mso-hide:all;font-size:1px;line-height:1px;color:$void;">$preheader</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="$void" style="background-color:$void;">
  <tr>
    <td align="center" class="wrap" style="padding:32px 14px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%;max-width:520px;">
        $header
        <tr>
          <td bgcolor="$panel" style="background-color:$panel;border:1px solid $hairline;border-radius:20px;">
            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
              <tr>
                <td bgcolor="$gold" style="background-color:$gold;height:3px;font-size:0;line-height:0;border-radius:20px 20px 0 0;">&nbsp;</td>
              </tr>
              <tr>
                <td class="card" style="padding:30px 30px 26px 30px;font-family:$font_text;">
                  <div style="font-size:10px;line-height:14px;letter-spacing:2.5px;text-transform:uppercase;color:$gold;font-weight:700;">$eyebrow</div>
                  <div style="margin-top:10px;font-family:$font_display;font-size:23px;line-height:30px;color:$ink;font-weight:700;">$title</div>
                  <div style="margin-top:10px;font-size:14px;line-height:22px;color:$mist;">$lead</div>
                  $code_block
                  $notes_block
                  $warning_block
                </td>
              </tr>
            </table>
          </td>
        </tr>
        $footer
      </table>
    </td>
  </tr>
</table>
</body>
</html>
""")


def _site_url() -> str:
    """Адрес сайта этой установки — из него берём логотип и ссылку в подвале."""
    try:
        from database.db_settings import get_effective_webapp_url

        return (get_effective_webapp_url() or "").strip().rstrip("/")
    except Exception:  # noqa: BLE001 — письмо должно уйти даже без настроек сайта
        return ""


def _site_label(site: str) -> str:
    host = urlparse(site).netloc if site else ""
    return host or site


def _header_block(brand: str, site: str) -> str:
    logo = ""
    if site:
        logo = (
            '<tr><td align="center" style="padding:0 0 14px 0;">'
            f'<img src="{html.escape(site)}/static/logo.png" width="64" height="64"'
            f' alt="{html.escape(brand)}"'
            ' style="display:block;width:64px;height:64px;border:0;outline:none;text-decoration:none;">'
            "</td></tr>"
        )
    wordmark = (
        '<tr><td align="center" style="padding:0 0 24px 0;'
        f"font-family:{_FONT_DISPLAY};font-size:14px;line-height:18px;"
        'letter-spacing:5px;text-transform:uppercase;'
        f'color:{_C_INK};font-weight:700;">{html.escape(brand)}</td></tr>'
    )
    return logo + wordmark


def _code_block(code: str) -> str:
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"'
        ' style="margin-top:22px;">'
        "<tr><td align=\"center\""
        f' bgcolor="{_C_CODE_BG}" style="background-color:{_C_CODE_BG};'
        f'border:1px solid #2A2B38;border-radius:14px;padding:18px 12px;">'
        '<span class="code"'
        f' style="font-family:{_FONT_MONO};font-size:32px;line-height:38px;'
        'font-weight:700;letter-spacing:9px;padding-left:9px;'
        f'color:{_C_GOLD_BRIGHT};">{html.escape(code)}</span>'
        "</td></tr></table>"
    )


def _notes_block(items) -> str:
    rows = []
    for text in items:
        rows.append(
            "<tr>"
            f'<td width="16" valign="top" style="padding:4px 0 0 0;font-family:{_FONT_TEXT};'
            f'font-size:14px;line-height:20px;color:{_C_GOLD};">•</td>'
            f'<td valign="top" style="padding:4px 0 0 0;font-family:{_FONT_TEXT};'
            f'font-size:13.5px;line-height:20px;color:{_C_MIST};">{html.escape(text)}</td>'
            "</tr>"
        )
    if not rows:
        return ""
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"'
        ' style="margin-top:18px;">' + "".join(rows) + "</table>"
    )


def _warning_block(text: str) -> str:
    if not text:
        return ""
    return (
        f'<div style="margin-top:22px;padding-top:18px;border-top:1px solid {_C_HAIRLINE_SOFT};'
        f"font-family:{_FONT_TEXT};font-size:12.5px;line-height:19px;"
        f'color:{_C_MIST_DIM};">{html.escape(text)}</div>'
    )


def _footer_block(brand: str, site: str) -> str:
    link = ""
    if site:
        link = (
            f'<br><a href="{html.escape(site)}" style="color:{_C_MIST};text-decoration:none;">'
            f"{html.escape(_site_label(site))}</a>"
        )
    return (
        '<tr><td align="center" style="padding:22px 8px 0 8px;'
        f"font-family:{_FONT_TEXT};font-size:11.5px;line-height:18px;color:{_C_FOOTER};\">"
        "Это автоматическое письмо — отвечать на него не нужно."
        f"{link}<br><span style=\"color:#3C404C;\">© {datetime.now().year} {html.escape(brand)}</span>"
        "</td></tr>"
    )


def render_email(
    brand_name: str,
    *,
    subject: str,
    eyebrow: str,
    title: str,
    lead: str,
    code: Optional[str] = None,
    notes=(),
    warning: str = "",
    preheader: str = "",
) -> str:
    """Собирает HTML письма в фирменном стиле. Без внешних CSS и картинок,
    кроме логотипа с сайта: его адрес подставляет каждая установка свой."""
    brand = (brand_name or "").strip() or "ECLIPSE Unlimited"
    site = _site_url()
    return _EMAIL_TEMPLATE.substitute(
        subject=html.escape(subject),
        preheader=html.escape(preheader or lead),
        void=_C_VOID,
        panel=_C_PANEL,
        hairline=_C_HAIRLINE,
        gold=_C_GOLD,
        ink=_C_INK,
        mist=_C_MIST,
        font_text=_FONT_TEXT,
        font_display=_FONT_DISPLAY,
        header=_header_block(brand, site),
        eyebrow=html.escape(eyebrow),
        title=html.escape(title),
        lead=html.escape(lead),
        code_block=_code_block(code) if code else "",
        notes_block=_notes_block(notes),
        warning_block=_warning_block(warning),
        footer=_footer_block(brand, site),
    )


# ==================== Письма ====================

def send_login_code(to_email: str, code: str, brand_name: str) -> None:
    """Отправляет код входа. Блокирующая: вызывать через asyncio.to_thread."""
    subject = f"Код входа в {brand_name}: {code}"
    body = (
        f"Код входа в {brand_name}: {code}\n\n"
        "Введите его на экране входа. Код действует 10 минут.\n"
        "Никому его не сообщайте.\n\n"
        "Если вы не запрашивали код, просто удалите это письмо.\n"
    )
    html_body = render_email(
        brand_name,
        subject=subject,
        preheader=f"Код входа: {code}. Действует 10 минут.",
        eyebrow="Вход в аккаунт",
        title="Ваш код входа",
        lead="Введите этот код на экране входа в приложении или в личном кабинете.",
        code=code,
        notes=("Код действует 10 минут", "Никому его не сообщайте"),
        warning="Если вы не запрашивали код, просто удалите это письмо — доступ не получит никто.",
    )
    send_message(to_email, subject, body, html_body=html_body)


def send_email_change_code(to_email: str, code: str, brand_name: str) -> None:
    """Код подтверждения новой почты при смене адреса в кабинете."""
    subject = f"{brand_name}: подтверждение новой почты — {code}"
    body = (
        f"Подтверждение новой почты в {brand_name}: {code}\n\n"
        "Введите код в приложении или в личном кабинете. Он действует 10 минут.\n"
        "Никому его не сообщайте.\n\n"
        "Если вы не меняли почту, просто удалите это письмо — адрес останется прежним.\n"
    )
    html_body = render_email(
        brand_name,
        subject=subject,
        preheader=f"Код подтверждения: {code}. Действует 10 минут.",
        eyebrow="Смена почты",
        title="Подтвердите новую почту",
        lead="Мы получили запрос на привязку этого адреса к аккаунту. Введите код, чтобы подтвердить его.",
        code=code,
        notes=("Код действует 10 минут", "Никому его не сообщайте"),
        warning="Если вы не меняли почту, просто удалите это письмо — адрес останется прежним.",
    )
    send_message(to_email, subject, body, html_body=html_body)


def send_test_message(to_email: str, brand_name: str) -> None:
    """Проверочное письмо из админки: подтверждает, что SMTP настроен верно."""
    subject = f"{brand_name}: проверка почты"
    body = (
        f"Это проверочное письмо {brand_name}.\n\n"
        "Если вы его видите, отправка почты настроена верно: коды входа и "
        "подтверждения смены почты будут доходить.\n"
    )
    html_body = render_email(
        brand_name,
        subject=subject,
        preheader="Проверка почты: всё настроено верно.",
        eyebrow="Проверка почты",
        title="Почта настроена",
        lead=(
            f"Это проверочное письмо {brand_name}. Если вы его видите, отправка "
            "почты работает верно."
        ),
        notes=("Коды входа доходят", "Подтверждения смены почты доходят"),
    )
    send_message(to_email, subject, body, html_body=html_body)


def _build_message(
    to_email: str,
    from_addr: str,
    subject: str,
    body: str,
    html_body: Optional[str] = None,
) -> EmailMessage:
    """Собирает письмо: обычный текст + HTML-версия в альтернативе."""
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_email
    msg["Date"] = formatdate(localtime=True)
    domain = from_addr.rsplit("@", 1)[-1] if "@" in from_addr else None
    msg["Message-ID"] = make_msgid(domain=domain)
    msg.set_content(body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    return msg


def send_message(
    to_email: str,
    subject: str,
    body: str,
    html_body: Optional[str] = None,
) -> None:
    """Отправка письма с настройками из админки (или secrets.env). Блокирующая."""
    cfg = smtp_config()
    missing = [field for field in REQUIRED_FIELDS if not cfg.get(field)]
    if missing:
        raise RuntimeError("SMTP не настроен: " + ", ".join(missing))

    msg = _build_message(to_email, cfg["from"], subject, body, html_body)

    host = cfg["host"]
    try:
        port = int(cfg.get("port") or 465)
    except ValueError:
        port = 465
    context = ssl.create_default_context()
    if port == 465:
        smtp = smtplib.SMTP_SSL(host, port, timeout=_SMTP_TIMEOUT_SECONDS, context=context)
    else:
        smtp = smtplib.SMTP(host, port, timeout=_SMTP_TIMEOUT_SECONDS)
    with smtp:
        if port != 465:
            smtp.starttls(context=context)
        smtp.login(cfg["user"], cfg["password"])
        smtp.send_message(msg)
