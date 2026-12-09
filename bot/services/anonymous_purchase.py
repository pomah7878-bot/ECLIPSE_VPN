"""
Провижининг VPN-ключей для анонимных покупок через публичную страницу
(без Telegram) — см. также database/db_payments.py (anonymous_purchases)
и bot/webapp/server.py (публичные эндпоинты /api/public/*).
"""
from bot.utils.inbounds import filter_inbounds_for_tariff_id
import logging
import time
import uuid as uuid_module
from bot.utils.ru_format import days_ru, format_rub

logger = logging.getLogger(__name__)


async def provision_anonymous_vpn_key(tariff_id: int, order_id: str, site_account_id: int = None) -> dict:
    """
    Создаёт полностью рабочий VPN-ключ для анонимной покупки — сразу,
    без ожидания захода в Telegram-бота.

    Если передан site_account_id — использует СТАБИЛЬНУЮ, постоянную
    служебную личность этого сайт-аккаунта (одну и ту же для ВСЕХ его
    покупок), что позволяет накапливать реферальные начисления и иметь
    собственный реферальный код. Если не передан (например, для
    заказов без явного логина на сайте) — как и раньше, создаётся
    ОДНОРАЗОВАЯ служебная личность с заведомо невозможным для
    реального Telegram отрицательным ID.

    При claim'е (см. claim_anonymous_purchase) ключ перепривязывается
    к реальному аккаунту клиента в нашей базе — сама панель 3x-ui не
    обновляется (это не влияет на работу бота, только на отображение
    владельца в самой панели для админа).

    Returns:
        dict с ключами: key_id, sub_url (может быть None), placeholder_user_id

    Raises:
        RuntimeError: если тариф/сервер не найден или провижининг не удался
    """
    from database.requests import (
        get_tariff_by_id, get_active_servers, create_initial_vpn_key,
        update_vpn_key_config, get_or_create_user,
    )
    from bot.services.vpn_api import get_client, get_client_subscription_inbounds, sync_key_to_panel_state, get_public_subscription_url_for_key
    from bot.handlers.admin.users_keys import generate_unique_email

    tariff = get_tariff_by_id(tariff_id)
    if not tariff:
        raise RuntimeError("Тариф не найден")

    servers = get_active_servers()
    if not servers:
        raise RuntimeError("Нет доступных серверов")
    server = servers[0]
    server_id = server["id"]

    if site_account_id:
        from database.db_accounts import get_or_create_placeholder_user_for_site_account
        from database.requests import get_user_by_id
        owner_user_id = get_or_create_placeholder_user_for_site_account(site_account_id)
        owner_row = get_user_by_id(owner_user_id)
        # v1.554: заказ из приложения — помечаем служебную личность клиента
        try:
            from database.db_payments import get_anonymous_purchase_by_order_id, mark_app_client
            _pur = get_anonymous_purchase_by_order_id(order_id)
            if _pur and _pur.get("from_app") and not owner_row.get("from_app"):
                mark_app_client(owner_user_id)
                _un = owner_row.get("username") or ""
                if _un.startswith("site_"):
                    from database.connection import get_db
                    with get_db() as _conn:
                        _conn.execute("UPDATE users SET username = ? WHERE id = ?", ("app_" + _un[5:], owner_user_id))
                    owner_row = get_user_by_id(owner_user_id)
        except Exception as _e:
            logger.warning(f"app-client mark failed for {order_id}: {_e}")
        placeholder_tg_id = owner_row["telegram_id"]
        placeholder_username = owner_row["username"]
    else:
        # Заведомо невозможный для реального Telegram ID — отрицательный,
        # на основе текущего времени в миллисекундах (гарантированно уникален)
        placeholder_tg_id = -int(time.time() * 1000)
        placeholder_username = f"anon_{order_id}"
        owner, _ = get_or_create_user(placeholder_tg_id, username=placeholder_username)
        owner_user_id = owner["id"]

    # Платформа заказа: сайт, Android/TV/Windows-приложение. Нужна и для
    # статистики, и чтобы карточка клиента показывала, откуда он пришёл.
    try:
        from database.db_payments import get_anonymous_purchase_by_order_id
        from database.db_users import set_user_platform
        from bot.services.platforms import is_native_platform
        _purchase = get_anonymous_purchase_by_order_id(order_id)
        _platform = ((_purchase or {}).get('platform') or '').strip()
        if _platform:
            set_user_platform(owner_user_id, _platform, overwrite=is_native_platform(_platform))
    except Exception as _platform_err:  # noqa: BLE001
        logger.debug(f"anonymous provisioning: платформа не сохранена: {_platform_err}")

    days = tariff.get("duration_days") or 30
    traffic_limit_bytes = (tariff.get("traffic_limit_gb", 0) or 0) * 1024 ** 3

    key_id = create_initial_vpn_key(owner_user_id, tariff_id, days, traffic_limit=traffic_limit_bytes)

    user_fake_dict = {"telegram_id": placeholder_tg_id, "username": placeholder_username}
    panel_email = generate_unique_email(user_fake_dict)
    sub_id = uuid_module.uuid4().hex

    client = await get_client(server_id)
    inbounds = await get_client_subscription_inbounds(client)
    inbounds = filter_inbounds_for_tariff_id(inbounds, tariff_id)
    if not inbounds:
        raise RuntimeError("На сервере нет доступных inbound")

    limit_gb = tariff.get("traffic_limit_gb", 0) or 0
    max_ips = tariff.get("max_ips", 1) or 1

    first_uuid = None
    first_inbound_id = None
    ready_count = 0
    for inb in inbounds:
        try:
            flow = await client.get_inbound_flow(inb["id"])
            res = await client.add_client(
                inbound_id=inb["id"], email=panel_email, total_gb=limit_gb,
                expire_days=days, limit_ip=max_ips, enable=True,
                tg_id=str(placeholder_tg_id), flow=flow, sub_id=sub_id,
            )
            if first_uuid is None or inb["id"] < first_inbound_id:
                first_uuid = res["uuid"]
                first_inbound_id = inb["id"]
            ready_count += 1
        except Exception as e:
            logger.warning(f"anonymous provisioning: не удалось создать клиента в inbound {inb['id']}: {e}")

    if ready_count == 0 or first_uuid is None or first_inbound_id is None:
        raise RuntimeError("Не удалось создать ни одного клиента на сервере")

    update_vpn_key_config(
        key_id=key_id, server_id=server_id, panel_inbound_id=first_inbound_id,
        panel_email=panel_email, client_uuid=first_uuid, sub_id=sub_id,
    )

    try:
        sync_stats = await sync_key_to_panel_state(key_id)
        if not sync_stats.get("ok", True):
            logger.warning(f"anonymous provisioning: ключ {key_id} синхронизирован не полностью: {sync_stats}")
    except Exception as e:
        logger.warning(f"anonymous provisioning: sync_key_to_panel_state упал для ключа {key_id}: {e}")

    from bot.services import cdn as _cdn
    await _cdn.grant_tariff_pack(key_id)

    sub_url = None
    try:
        sub_url = await get_public_subscription_url_for_key({"sub_id": sub_id, "server_id": server_id})
    except Exception as e:
        logger.warning(f"anonymous provisioning: не удалось получить sub_url для ключа {key_id}: {e}")

    return {"key_id": key_id, "sub_url": sub_url, "placeholder_user_id": owner_user_id}


async def get_account_info_by_claim_code(claim_code: str) -> dict:
    """
    Возвращает информацию о ключе для личного кабинета по коду доступа
    (тот же claim_code, что и для привязки к Telegram) — трафик, срок
    действия, ссылка подписки.

    Returns:
        dict: {"ok": bool, "message"?: str, ...данные ключа при ok=True}
    """
    from database.requests import get_anonymous_purchase_by_claim_code, get_key_details_by_id

    purchase = get_anonymous_purchase_by_claim_code(claim_code)
    if not purchase or not purchase.get("vpn_key_id"):
        return {"ok": False, "message": "Код не найден или ключ ещё не готов. Проверьте правильность ввода."}

    key = get_key_details_by_id(purchase["vpn_key_id"])
    if not key:
        return {"ok": False, "message": "Ключ не найден. Обратитесь в поддержку."}

    return {
        "ok": True,
        "key_id": key["id"],
        "sub_url": purchase.get("sub_url"),
        "tariff_name": key.get("tariff_name"),
        "expires_at": key.get("expires_at"),
        "traffic_used": key.get("traffic_used") or 0,
        "traffic_limit": key.get("traffic_limit") or 0,
        "is_active": bool(key.get("is_active")),
        "already_claimed_to_telegram": purchase.get("status") == "claimed",
    }


async def renew_anonymous_vpn_key(key_id: int, tariff_id: int, payment_type: str = "yookassa_qr", from_app: bool = False) -> dict:
    """
    Продлевает уже существующий ключ (личный кабинет на сайте) — без
    выпуска нового, без затрагивания панели напрямую (используется тот же
    надёжный путь, что и в самом боте).

    Args:
        payment_type: "yookassa_qr" или "balance" — как был оплачен ЭТОТ
            конкретный вызов продления (для уведомления админам — см. ниже).

    Returns:
        dict: {"ok": bool, "message": str}
    """
    from database.requests import get_tariff_by_id
    from bot.services.key_lifecycle import renew_key_access

    tariff = get_tariff_by_id(tariff_id)
    if not tariff:
        return {"ok": False, "message": "Тариф не найден."}

    from bot.services import cdn as _cdn
    if _cdn.is_cdn_tariff(tariff_id):
        res = await _cdn.activate_pack(key_id, gb=_cdn.get_cdn_pack_gb(), days=_cdn.get_cdn_pack_days(), is_free=False)
        if not res.get("ok"):
            return {"ok": False, "message": "Не удалось подключить пакет CDN. Обратитесь в поддержку."}
        return {"ok": True, "message": _cdn.paid_message_short()}

    days = tariff.get("duration_days") or 30
    result = await renew_key_access(key_id, days, reset_traffic=True, tariff_id=tariff_id,
                                    source='site_payment', reference_id=payment_type)

    if not result.get("db_updated"):
        return {"ok": False, "message": "Не удалось продлить ключ. Обратитесь в поддержку."}

    # Уведомление админам о продлении — раньше отсутствовало для ВСЕХ
    # сайтовых путей продления (QR на весь аккаунт, QR на конкретный
    # ключ, оплата балансом конкретного ключа), в отличие от продления
    # через сам бот и от НОВЫХ покупок с сайта, которые уже уведомляли.
    # Собрано здесь же, а не в каждом из вызывающих обработчиков
    # (bot/webapp/server.py), чтобы гарантированно покрыть все текущие и
    # будущие пути продления через эту функцию разом.
    try:
        from bot.services.notifications import notify_admins_payment
        from bot.utils.runtime_state import get_bot_instance
        from database.requests import get_vpn_key_by_id, get_user_by_id, get_site_account_by_placeholder_user_id

        key = get_vpn_key_by_id(key_id)
        owner = get_user_by_id(key["user_id"]) if key and key.get("user_id") else None
        telegram_id = owner.get("telegram_id") if owner else None
        # Служебные ("placeholder") личности анонимных сайтовых аккаунтов
        # используют заведомо невозможный отрицательный telegram_id (см.
        # provision_anonymous_vpn_key) — для них показываем уведомление как
        # сайтовую покупку (🌐 email/провайдер), а не как реального
        # пользователя бота с (нерабочей) ссылкой tg://user?id=-123...
        is_real_telegram_user = bool(telegram_id and telegram_id > 0)

        notify_order = {
            "order_id": f"site-renew-key-{key_id}",
            "_payment_action": "renewal",
            "tariff_id": tariff_id,
            "tariff_name": tariff.get("name") or "—",
            "vpn_key_id": key_id,
            "payment_type": payment_type,
            "price_rub": tariff.get("price_rub") or 0,
            "final_amount_cents": int(round(float(tariff.get("price_rub") or 0) * 100)),
            "from_app": from_app,
        }
        if is_real_telegram_user:
            notify_order["user_id"] = key["user_id"]
        else:
            buyer_label = "🌐 сайт (личный кабинет)"
            site_account = get_site_account_by_placeholder_user_id(key["user_id"]) if key and key.get("user_id") else None
            _icon = "📱" if from_app else "🌐"
            if site_account and site_account.get("email"):
                buyer_label = f"{_icon} {site_account['email']}"
            elif site_account and site_account.get("provider"):
                buyer_label = f"{_icon} сайт ({site_account['provider']})"
            notify_order["user_id"] = None
            notify_order["_site_buyer_label"] = buyer_label

        bot_instance = get_bot_instance()
        if bot_instance:
            await notify_admins_payment(bot_instance, notify_order)
    except Exception as notify_err:
        logger.warning(f"Ошибка отправки уведомления админам о продлении ключа {key_id} с сайта: {notify_err}")

    return {"ok": True, "message": f"Ключ продлён на {days_ru(days)}."}


async def claim_anonymous_purchase(claim_code: str, telegram_id: int, username: str | None = None) -> dict:
    """
    Привязывает ранее купленный анонимно ключ к реальному Telegram-аккаунту.

    Returns:
        dict: {"ok": bool, "message": str, "key_id": int | None}
    """
    from database.requests import (
        get_anonymous_purchase_by_claim_code, mark_anonymous_purchase_claimed,
        get_or_create_user, reassign_vpn_key_owner, link_oauth_to_site_account,
    )

    purchase = get_anonymous_purchase_by_claim_code(claim_code)
    if not purchase:
        return {"ok": False, "message": "Код не найден. Проверьте правильность ввода.", "key_id": None}

    if purchase["status"] == "claimed":
        if purchase.get("claimed_by_telegram_id") == telegram_id:
            # Ретроактивно связываем OAuth-аккаунт, если это не было сделано
            # раньше (например, покупка/клейм были до появления этой логики).
            site_account_id = purchase.get("site_account_id")
            if site_account_id:
                try:
                    link_oauth_to_site_account(site_account_id, telegram_id)
                except Exception as e:
                    logger.warning(f"Не удалось связать site_account {site_account_id} с telegram_id {telegram_id}: {e}")
            try:
                from bot.services import trial_guard
                trial_guard.transfer_claimed_purchase(purchase, telegram_id)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"Не удалось перенести отметку о пробнике (повторный claim) на {telegram_id}: {e}")
            return {"ok": True, "message": "Этот ключ уже привязан к вашему аккаунту — он в разделе «Мои ключи».", "key_id": purchase.get("claimed_vpn_key_id")}
        return {"ok": False, "message": "Этот код уже был использован ранее.", "key_id": None}

    if purchase["status"] != "paid":
        return {"ok": False, "message": "Оплата по этому коду ещё не подтверждена. Подождите немного и попробуйте снова.", "key_id": None}

    key_id = purchase.get("vpn_key_id")
    if not key_id:
        return {"ok": False, "message": "Ключ ещё не готов. Подождите немного и попробуйте снова.", "key_id": None}

    real_user, _ = get_or_create_user(telegram_id, username=username)
    real_user_id = real_user["id"]

    if not reassign_vpn_key_owner(key_id, real_user_id):
        return {"ok": False, "message": "Не удалось привязать ключ. Обратитесь в поддержку.", "key_id": None}

    mark_anonymous_purchase_claimed(claim_code, telegram_id, key_id)

    # Служебный users-двойник гостевой покупки (site_*/anon_*) больше не нужен:
    # переносим его платежи/покупки/баланс на реального Telegram-пользователя.
    _placeholder_id = purchase.get("placeholder_user_id")
    if _placeholder_id:
        try:
            from database.connection import get_db
            from database.db_accounts import merge_placeholder_user_into
            with get_db() as conn:
                merge_placeholder_user_into(conn, int(_placeholder_id), int(real_user_id))
        except Exception as e:
            logger.warning(f"Не удалось слить placeholder покупки {claim_code}: {e}")

    # Если покупка была сделана через сайт под OAuth-аккаунтом (Google/Яндекс/VK) —
    # связываем ЭТОТ аккаунт с реальным telegram_id, чтобы при следующем входе
    # через тот же OAuth сразу показывались все реальные ключи, а не только
    # тот, что был куплен изначально.
    site_account_id = purchase.get("site_account_id")
    if site_account_id:
        try:
            link_oauth_to_site_account(site_account_id, telegram_id)
        except Exception as e:
            logger.warning(f"Не удалось связать site_account {site_account_id} с telegram_id {telegram_id}: {e}")

    # Пробник, полученный на сайте, должен считаться использованным и в
    # Telegram — иначе тем же человеком можно взять второй пробник в боте.
    try:
        from bot.services import trial_guard
        trial_guard.transfer_claimed_purchase(purchase, telegram_id)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Не удалось перенести отметку о пробнике на telegram_id {telegram_id}: {e}")

    return {"ok": True, "message": "Готово! Ключ теперь в разделе «Мои ключи».", "key_id": key_id}


async def _alert_admins(text: str) -> None:
    """Короткое уведомление всем админам (сбой выдачи после оплаты и т.п.)."""
    try:
        from config import ADMIN_IDS
        from bot.utils.runtime_state import get_bot_instance
        bot_instance = get_bot_instance()
        if not bot_instance:
            return
        for admin_id in list(ADMIN_IDS)[:5]:
            try:
                from bot.utils.notify_kb import with_home
                await bot_instance.send_message(admin_id, text, parse_mode="HTML", reply_markup=with_home())
            except Exception as e:  # noqa: BLE001
                logger.warning("Не доставлено админу уведомление %s: %s", admin_id, e)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Не удалось уведомить админов: {e}")


async def complete_renewal_purchase(purchase: dict) -> dict:
    """Оформляет уже оплаченное сайтовое ПРОДЛЕНИЕ. Если не вышло — заказ возвращается
    в ожидание (ключ при сбое не продлевается, поэтому повтор безопасен).

    Returns: {"ok": bool, "message": str}"""
    from database.db_payments import reopen_anonymous_purchase
    order_id = purchase["order_id"]
    try:
        result = await renew_anonymous_vpn_key(purchase["renewal_of_key_id"], purchase["tariff_id"], from_app=bool(purchase.get("from_app")))
    except Exception as e:  # noqa: BLE001
        logger.error(f"Продление по заказу {order_id} не оформлено: {e}")
        result = {"ok": False, "message": "Не удалось оформить продление. Попробуйте ещё раз через минуту."}
    if not result.get("ok"):
        reopen_anonymous_purchase(order_id)
        logger.warning(f"Сайтовое продление {order_id}: заказ возвращён в ожидание для повтора")
    return result


async def check_and_complete_anonymous_payment(order_id: str) -> dict:
    """Проверяет статус анонимного (сайтового) платежа в YooKassa и, если
    оплата прошла, провижинит рабочий VPN-ключ — идемпотентно (повторный
    вызов для уже оплаченного заказа просто возвращает текущее
    состояние, не создавая ключ повторно).

    Общая логика для двух вызывающих сторон:
    1. Обычная (быстрая) проверка сразу после оплаты — пока клиент
       смотрит на страницу и ждёт подтверждения (handle_public_pay_check)
    2. Фоновая автопроверка (run_anonymous_payment_auto_check_scheduler) —
       подстраховка на случай, если клиент закрыл вкладку/ушёл со
       страницы ДО того, как быстрая проверка успела подтвердить оплату

    Returns: {"status": "paid"|"pending"|"failed"|"not_found", "claim_code": ..., "sub_url": ...}
    """
    from database.db_payments import (
        get_anonymous_purchase_by_order_id, mark_anonymous_purchase_paid,
        save_anonymous_purchase_provisioning,
    )
    from bot.services.billing import check_yookassa_payment_status

    purchase = get_anonymous_purchase_by_order_id(order_id)
    if not purchase:
        return {"status": "not_found"}

    if purchase["status"] in ("paid", "claimed"):
        return {"status": "paid", "claim_code": purchase["claim_code"], "sub_url": purchase.get("sub_url")}

    payment_id = purchase.get("yookassa_payment_id")
    if not payment_id:
        return {"status": "pending"}

    try:
        yk_status = await check_yookassa_payment_status(payment_id)
    except Exception as e:
        logger.error(f"Автопроверка анонимного платежа {order_id}: ошибка запроса статуса: {e}")
        return {"status": "pending"}

    if yk_status != "succeeded":
        status_map = {"pending": "pending", "waiting_for_capture": "pending", "canceled": "failed"}
        return {"status": status_map.get(yk_status, "pending")}

    if not mark_anonymous_purchase_paid(order_id, payment_id):
        # Уже мог обработаться параллельным запросом (двойной опрос) — перечитываем
        purchase = get_anonymous_purchase_by_order_id(order_id)
        if purchase and purchase["status"] in ("paid", "claimed"):
            return {"status": "paid", "claim_code": purchase["claim_code"], "sub_url": purchase.get("sub_url")}
        return {"status": "pending"}

    if purchase.get("renewal_of_key_id"):
        # Продление существующего ключа: НЕ выпускаем новый (раньше автопроверка выпускала лишний ключ)
        renewed = await complete_renewal_purchase(purchase)
        if renewed.get("ok"):
            return {"status": "paid", "message": renewed.get("message")}
        return {"status": "pending", "message": renewed.get("message")}

    sub_url = None
    provisioned_key_id = None
    try:
        result = await provision_anonymous_vpn_key(purchase["tariff_id"], order_id, site_account_id=purchase.get("site_account_id"))
        save_anonymous_purchase_provisioning(order_id, result["key_id"], result["sub_url"], result["placeholder_user_id"])
        sub_url = result["sub_url"]
        provisioned_key_id = result["key_id"]
    except Exception as e:
        logger.error(f"Автопроверка анонимного платежа {order_id}: ошибка провижининга ключа: {e}")
        # Оплата прошла успешно, но с выдачей ключа проблема — код привязки
        # у клиента всё равно есть, ключ можно довыдать вручную по order_id.
        await _alert_admins(
            "⚠️ <b>Оплачена покупка с сайта, ключ не выдан</b>\n\n"
            f"Заказ: <code>{order_id}</code>\nОшибка: {str(e)[:200]}\n\n"
            "Выдайте ключ вручную по этому заказу."
        )

    # Реферальное начисление и уведомление админам — раньше НИ ОДНО из
    # этих двух действий не происходило для реальных покупок с сайта:
    # billing._run_payment_post_actions (где живёт эта логика для бота)
    # вызывается только из потока оплаты БОТА, а сайтовый поток идёт
    # через ЭТУ функцию отдельно и никогда её не вызывал. Обнаружено на
    # практике (Артём — "не приходят уведомления в бот при покупке с сайта").
    from database.requests import get_tariff_by_id
    tariff = get_tariff_by_id(purchase["tariff_id"])
    days = (tariff.get("duration_days") if tariff else None) or 30
    # ВАЖНО: price_cents в тарифах — это поле для ДОЛЛАРОВ/крипты (пара с
    # price_stars), а НЕ рублёвая цена в копейках! Рублёвая цена — в
    # ОТДЕЛЬНОМ поле price_rub. Сайтовые покупки идут через ЮKassa
    # (рубли), поэтому final_amount_cents нужно строить из price_rub*100
    # (как это делает сам бот для рублёвых платежей — см.
    # bot/handlers/user/payments/balance.py: final_amount_cents = amount_rub * 100),
    # а не из price_cents напрямую. Раньше здесь по ошибке брали
    # price_cents — из-за этого суммы в уведомлениях о сайтовых покупках
    # показывались заниженными в десятки/сотни раз (например, "2,33 ₽"
    # вместо настоящих 233 ₽).
    price_rub_value = (tariff.get("price_rub") if tariff else None) or 0
    amount_cents = int(round(price_rub_value * 100))
    # v1.314: если покупка шла по промокоду/совместной акции — в уведомлении сумма со скидкой
    try:
        _promo_final = (purchase.get("promo_final_cents") if hasattr(purchase, "get") else None)
        if _promo_final:
            amount_cents = int(_promo_final)
            price_rub_value = amount_cents / 100
    except Exception:
        pass

    try:
        from database.requests import get_site_referrer_code_for_order, get_user_by_referral_code
        from bot.services.billing import process_site_referral_reward

        site_ref_code = get_site_referrer_code_for_order(order_id)
        if site_ref_code:
            referrer = get_user_by_referral_code(site_ref_code)
            from bot.services.billing import site_referral_allowed
            if referrer and site_referral_allowed(order_id, referrer):
                await process_site_referral_reward(
                    referrer["id"], days, amount_cents, "yookassa_qr", bot=None, order={"order_id": order_id},
                )
    except Exception as site_ref_err:
        logger.warning(f"Ошибка начисления сайтового реферального вознаграждения для order={order_id}: {site_ref_err}")

    try:
        from bot.services.notifications import notify_admins_payment
        from bot.utils.runtime_state import get_bot_instance

        buyer_label = f"🌐 сайт ({purchase.get('site_account_id')})"
        if purchase.get("site_account_id"):
            from database.requests import get_site_account_by_id
            site_account = get_site_account_by_id(purchase["site_account_id"])
            _icon = "📱" if purchase.get("from_app") else "🌐"
            if site_account and site_account.get("email"):
                buyer_label = f"{_icon} {site_account['email']}"
            elif site_account and site_account.get("provider"):
                buyer_label = f"{_icon} сайт ({site_account['provider']})"

        notify_order = {
            "order_id": order_id,
            "user_id": None,
            "_site_buyer_label": buyer_label,
            "_payment_action": "new_key",
            "tariff_id": purchase["tariff_id"],
            "tariff_name": tariff.get("name") if tariff else "—",
            "vpn_key_id": provisioned_key_id,
            "payment_type": "yookassa_qr",
            "final_amount_cents": amount_cents,
            "price_rub": price_rub_value,
            "from_app": bool(purchase.get("from_app")),
        }
        bot_instance = get_bot_instance()
        if bot_instance:
            await notify_admins_payment(bot_instance, notify_order)
    except Exception as notify_err:
        logger.warning(f"Ошибка отправки уведомления админам о сайтовой покупке order={order_id}: {notify_err}")

    purchase = get_anonymous_purchase_by_order_id(order_id)
    return {"status": "paid", "claim_code": purchase["claim_code"], "sub_url": sub_url}


async def complete_anonymous_purchase_via_balance(account_id: int, tariff_id: int, promo_code: str | None = None, from_app: bool = False, platform: str = 'web') -> dict:
    """Оформляет НОВУЮ покупку с сайта (личный кабинет, залогинен) сразу за
    счёт личного баланса — без ЮKassa/QR, синхронно в один вызов.

    Использует ту же схему учёта (anonymous_purchases +
    provision_anonymous_vpn_key), что и обычная сайтовая покупка через
    ЮKassa (см. check_and_complete_anonymous_payment) — это важно для
    чисто сайтовых аккаунтов без Telegram: их кабинет (handle_public_
    account_session, ветка oauth_new) находит ключ именно через
    get_latest_purchase_for_account(account_id), а не напрямую по
    владельцу ключа.

    Returns: {"ok": bool, "message"?: str, "claim_code"?: str,
              "sub_url"?: str, "key_id"?: int,
              "insufficient"?: bool, "balance_cents"?: int, "required_cents"?: int}
    """
    import time as _time
    from database.requests import get_tariff_by_id, get_site_account_by_id
    from database.db_payments import (
        create_anonymous_purchase, mark_anonymous_purchase_paid,
        save_anonymous_purchase_provisioning, get_anonymous_purchase_by_order_id,
    )
    from database.db_accounts import link_purchase_to_account
    from bot.services.balance import debit_user_balance, credit_user_balance

    account = get_site_account_by_id(account_id)
    if not account:
        return {"ok": False, "message": "Аккаунт не найден."}

    tariff = get_tariff_by_id(tariff_id)
    if not tariff:
        return {"ok": False, "message": "Тариф не найден."}
    from bot.services.cdn import is_cdn_tariff
    if not tariff.get("is_active") or is_cdn_tariff(tariff_id):
        return {"ok": False, "message": "Тариф не найден."}

    price_cents = int(round(float(tariff.get("price_rub") or 0) * 100))
    if price_cents <= 0:
        return {"ok": False, "message": "Некорректная цена тарифа."}

    # v1.314: промокод / совместная акция, сохранённые в браузере
    from bot.services import site_promo as _sp
    promo_quote = _sp.price_for_site(promo_code, tariff)
    if promo_quote["applied"]:
        price_cents = promo_quote["final_cents"]

    if account.get("telegram_id"):
        from database.requests import get_user_internal_id
        internal_user_id = get_user_internal_id(account["telegram_id"])
    else:
        from database.db_accounts import get_or_create_placeholder_user_for_site_account
        internal_user_id = get_or_create_placeholder_user_for_site_account(account_id)

    if not internal_user_id:
        return {"ok": False, "message": "Не удалось определить владельца аккаунта."}

    order_reference = f"site-buy-{account_id}-{int(_time.time() * 1000)}"
    debit_result = await debit_user_balance(
        internal_user_id, price_cents,
        source="payment_balance", reason="Покупка нового ключа с сайта (оплата балансом)",
        reference_type="site_purchase", reference_id=order_reference,
        metadata={"tariff_id": tariff_id},
    )
    if not debit_result.get("ok"):
        if debit_result.get("status") == "insufficient_funds":
            return {
                "ok": False, "insufficient": True,
                "message": "Недостаточно средств на балансе для этого тарифа.",
                "balance_cents": debit_result.get("balance_before", 0),
                "required_cents": price_cents,
            }
        return {"ok": False, "message": "Не удалось списать баланс."}

    order_id = f"SITEBAL{int(_time.time() * 1000)}{account_id}"
    claim_code = create_anonymous_purchase(order_id, tariff_id, from_app=from_app, platform=platform)
    _sp.tag_purchase(order_id, promo_quote)
    link_purchase_to_account(order_id, account_id)
    # yookassa_payment_id тут не платёж ЮKassa, а просто метка источника —
    # колонка текстовая и повторно не используется после статуса 'paid'.
    mark_anonymous_purchase_paid(order_id, f"balance:{account_id}")

    sub_url = None
    provisioned_key_id = None
    try:
        result = await provision_anonymous_vpn_key(tariff_id, order_id, site_account_id=account_id)
        save_anonymous_purchase_provisioning(order_id, result["key_id"], result["sub_url"], result["placeholder_user_id"])
        sub_url = result["sub_url"]
        provisioned_key_id = result["key_id"]
    except Exception as e:
        logger.error(f"Оплата балансом (сайт, покупка) account={account_id}: провижининг не удался для {order_id}: {e}")
        # В отличие от ЮKassa здесь нет отдельного окна "оплата прошла, ключ
        # довыдадим вручную" — деньги уже списаны прямо сейчас, поэтому
        # при сбое провижининга сразу возвращаем их клиенту.
        await credit_user_balance(
            internal_user_id, price_cents,
            source="refund", reason="Возврат за неудавшуюся покупку ключа с сайта (баланс)",
            reference_type="site_purchase", reference_id=order_reference,
            metadata={"tariff_id": tariff_id},
        )
        return {"ok": False, "message": "Не удалось выпустить ключ. Средства возвращены на баланс."}

    days = tariff.get("duration_days") or 30
    try:
        from database.requests import get_site_referrer_code_for_order, get_user_by_referral_code
        from bot.services.billing import process_site_referral_reward

        site_ref_code = get_site_referrer_code_for_order(order_id)
        if site_ref_code:
            referrer = get_user_by_referral_code(site_ref_code)
            if referrer:
                await process_site_referral_reward(
                    referrer["id"], days, price_cents, "balance", bot=None, order={"order_id": order_id},
                )
    except Exception as site_ref_err:
        logger.warning(f"Ошибка начисления сайтового реферального вознаграждения для order={order_id} (баланс): {site_ref_err}")

    try:
        from bot.services.notifications import notify_admins_payment
        from bot.utils.runtime_state import get_bot_instance

        _icon = "📱" if from_app else "🌐"
        buyer_label = f"{_icon} сайт ({account_id}, баланс)"
        if account.get("email"):
            buyer_label = f"{_icon} {account['email']} (баланс)"
        elif account.get("provider"):
            buyer_label = f"{_icon} сайт ({account['provider']}, баланс)"

        notify_order = {
            "order_id": order_id, "user_id": None, "_site_buyer_label": buyer_label,
            "_payment_action": "new_key",
            "tariff_id": tariff_id, "tariff_name": tariff.get("name") or "—",
            "vpn_key_id": provisioned_key_id, "payment_type": "balance",
            "final_amount_cents": price_cents, "price_rub": price_cents / 100,
            "from_app": from_app,
        }
        bot_instance = get_bot_instance()
        if bot_instance:
            await notify_admins_payment(bot_instance, notify_order)
    except Exception as notify_err:
        logger.warning(f"Ошибка отправки уведомления админам о сайтовой покупке order={order_id} (баланс): {notify_err}")

    purchase = get_anonymous_purchase_by_order_id(order_id)
    return {
        "ok": True,
        "claim_code": purchase["claim_code"] if purchase else claim_code,
        "sub_url": sub_url,
        "key_id": provisioned_key_id,
    }
