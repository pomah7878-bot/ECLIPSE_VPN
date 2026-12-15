"""Проверка каскадов: outbound мастера → inbound ноды.

Каскад 3x-ui — это outbound на панели-мастере, который ведёт на inbound ноды
(например, «🇩🇪 reality-To_DE» → нода Германии). Если параметры REALITY у outbound
и inbound разошлись (serverName, publicKey, shortId, порт, UUID клиента), трафик
через каскад не идёт, хотя обе панели выглядят рабочими: REALITY-аутентификация
падает на входе. Проверка сверяет живой Xray-конфиг мастера с настройками
inbound'ов нод и показывает расхождения понятным админу текстом.

Проверка только читает данные:
  • GET /panel/api/server/getConfigJson — живой Xray-конфиг мастера;
  • get_nodes() — список нод панели;
  • get_inbounds(include_ignored=True) — inbound'ы (включая скрытые/CDN).

Чистые функции (analyze_cascades, cascade_check_from) не обращаются к сети и БД —
их удобно проверять тестами. Сетевую часть делает check_cascades().
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

Check = Tuple[str, str, str]

TITLE = "Каскады"
CONFIG_ENDPOINT = "/panel/api/server/getConfigJson"
REQUEST_TIMEOUT = 10.0
DETAIL_LIMIT = 400

# Служебные outbound'ы Xray — каскадами не считаются.
_NON_CASCADE_TAGS = {"direct", "blocked", "api", "freedom", "blackhole", "warp", "dns"}


# ── разбор данных ────────────────────────────────────────────────────────────

class _ConfigError(Exception):
    """Панель ответила, но живой Xray-конфиг не разобран."""


def _as_dict(value: Any) -> Dict[str, Any]:
    """JSON-строка или dict → dict; всё остальное → {}."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _as_list(value: Any) -> List[Any]:
    """Список, JSON-строка списка или строка через запятую → list; иначе []."""
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, str):
            return [parsed] if parsed.strip() else []
        if isinstance(parsed, dict):
            return []
        if "," in text:
            return [part.strip() for part in text.split(",") if part.strip()]
        return [text]
    return []


def _first_dict(value: Any) -> Dict[str, Any]:
    """Первый dict из списка (или сам dict); иначе {}."""
    items = _as_list(value)
    if not items and isinstance(value, dict):
        items = [value]
    for item in items:
        if isinstance(item, dict):
            return item
    return {}


def _to_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            return None
    return None


def _norm_addr(value: Any) -> str:
    """Адрес для сравнения: без пробелов, регистра и завершающей точки."""
    return str(value or "").strip().lower().rstrip(".")


def _id_key(value: Any) -> str:
    """Идентификатор (id ноды / nodeId / id inbound'а) к одному виду."""
    number = _to_int(value)
    if number is not None:
        return str(number)
    return str(value or "").strip()


def _flag_disabled(obj: Any) -> bool:
    """Явно выключен ли объект (enable=false/0). Отсутствие поля — не выключен."""
    if not isinstance(obj, dict) or "enable" not in obj:
        return False
    value = obj.get("enable")
    if value is None:
        return False
    if isinstance(value, str):
        return value.strip().lower() in ("false", "0", "no", "off")
    return value is False or value == 0


# ── outbound'ы мастера ───────────────────────────────────────────────────────

def _outbound_target(settings: Dict[str, Any]) -> Tuple[str, Optional[int], str, str]:
    """Адрес, порт, UUID и flow каскада. Поддерживает плоский формат и vnext."""
    vnext = _first_dict(settings.get("vnext"))
    users = _as_list(vnext.get("users"))
    user = next((item for item in users if isinstance(item, dict)), {})
    address = vnext.get("address") or settings.get("address") or ""
    port_raw = vnext.get("port") if vnext.get("port") not in (None, "") else settings.get("port")
    uuid = (user.get("id") or user.get("uuid")
            or settings.get("id") or settings.get("uuid") or "")
    flow = user.get("flow") or settings.get("flow") or ""
    return str(address).strip(), _to_int(port_raw), str(uuid).strip(), str(flow).strip()


def _node_name(node: Dict[str, Any]) -> str:
    name = str(node.get("name") or "").strip()
    if name:
        return name
    address = str(node.get("address") or "").strip()
    if address:
        return address
    key = _id_key(node.get("id"))
    return f"#{key}" if key else "без имени"


def _nodes_label(nodes: List[Dict[str, Any]]) -> str:
    names: List[str] = []
    for node in nodes or []:
        name = _node_name(node)
        if name and name not in names:
            names.append(name)
    return ", ".join(names) or "без имени"


def _node_index(nodes: Any) -> Dict[str, List[Dict[str, Any]]]:
    """Адрес ноды → список нод с этим адресом."""
    index: Dict[str, List[Dict[str, Any]]] = {}
    for node in _as_list(nodes):
        if not isinstance(node, dict):
            continue
        address = _norm_addr(node.get("address"))
        if not address:
            continue
        index.setdefault(address, []).append(node)
    return index


def _cascade_candidates(live_config: Any, nodes: Any) -> List[Dict[str, Any]]:
    """Outbound'ы-каскады: VLESS + REALITY, чей адрес совпадает с адресом ноды."""
    config = _as_dict(live_config)
    index = _node_index(nodes)
    if not index:
        return []
    candidates: List[Dict[str, Any]] = []
    for position, outbound in enumerate(_as_list(config.get("outbounds"))):
        if not isinstance(outbound, dict):
            continue
        try:
            if str(outbound.get("protocol") or "").strip().lower() != "vless":
                continue
            tag = str(outbound.get("tag") or "").strip()
            if tag.lower() in _NON_CASCADE_TAGS:
                continue
            stream = _as_dict(outbound.get("streamSettings"))
            reality = _as_dict(stream.get("realitySettings"))
            security = str(stream.get("security") or "").strip().lower()
            if security != "reality" and not reality:
                continue
            settings = _as_dict(outbound.get("settings"))
            address, port, uuid, flow = _outbound_target(settings)
            nodes_for_address = index.get(_norm_addr(address))
            if not nodes_for_address:
                continue
            candidates.append({
                "position": position,
                "tag": tag,
                "address": address,
                "port": port,
                "uuid": uuid,
                "flow": flow,
                "stream": stream,
                "reality": reality,
                "nodes": nodes_for_address,
            })
        except Exception as e:  # noqa: BLE001
            logger.debug("Каскад #%s пропущен: %s", position, type(e).__name__)
    return candidates


# ── inbound'ы нод ────────────────────────────────────────────────────────────

def _pick_field(raw: Dict[str, Any], inbound: Dict[str, Any], field: str) -> Any:
    """Непустое значение поля: сначала из _raw, затем из самого inbound."""
    for value in (raw.get(field), inbound.get(field)):
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, (dict, list)) and not value:
            continue
        return value
    return None


def _inbound_view(inbound: Dict[str, Any]) -> Dict[str, Any]:
    """Приводит inbound (в т.ч. с _raw и JSON-строками) к удобному виду."""
    raw = _as_dict(inbound.get("_raw"))
    meta: Dict[str, Any] = dict(raw)
    meta.update({k: v for k, v in inbound.items() if k not in ("_raw", "settings", "streamSettings")})
    settings = _as_dict(_pick_field(raw, inbound, "settings"))
    stream = _as_dict(_pick_field(raw, inbound, "streamSettings"))
    reality = _as_dict(stream.get("realitySettings")) if stream else {}
    if not reality:
        reality = _as_dict(meta.get("realitySettings"))
    clients = [client for client in _as_list(settings.get("clients")) if isinstance(client, dict)]
    return {
        "meta": meta,
        "settings": settings,
        "stream": stream,
        "reality": reality,
        "clients": clients,
        "protocol": str(meta.get("protocol") or "").strip().lower(),
        "security": str(stream.get("security") or meta.get("security") or "").strip().lower(),
        "node_id": _id_key(meta.get("nodeId")),
        "inbound_id": _id_key(meta.get("id")),
        "tag": str(meta.get("tag") or "").strip(),
        "remark": str(meta.get("remark") or "").strip(),
        "disabled": _flag_disabled(meta),
    }


def _inbound_label(view: Dict[str, Any]) -> str:
    return view.get("remark") or view.get("tag") or (
        f"#{view['inbound_id']}" if view.get("inbound_id") else "")


def _is_reality_view(view: Dict[str, Any]) -> bool:
    return view["security"] == "reality" or bool(view["reality"])


def _external_ports(view: Dict[str, Any]) -> List[int]:
    """Порты externalProxy inbound'а (в разных версиях 3x-ui лежат в разных местах)."""
    ports: List[int] = []
    for source in (view["reality"], view["stream"], view["meta"]):
        raw = source.get("externalProxy")
        items = _as_list(raw)
        if not items and isinstance(raw, dict):
            items = [raw]
        for item in items:
            if not isinstance(item, dict):
                continue
            port = _to_int(item.get("port"))
            if port and port not in ports:
                ports.append(port)
    return ports


def _expected_ports(view: Dict[str, Any]) -> Tuple[List[int], str]:
    """Порт(ы), на которые должен идти каскад: externalProxy, иначе port inbound'а."""
    external = _external_ports(view)
    if external:
        return external, "externalProxy"
    port = _to_int(view["meta"].get("port"))
    return ([port] if port is not None else []), "inbound"


def _client_uuid(client: Dict[str, Any]) -> str:
    return str(client.get("id") or client.get("uuid") or "").strip().lower()


def _find_target(candidate: Dict[str, Any], views: List[Dict[str, Any]]
                 ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Целевой inbound на ноде: сначала по UUID клиента, затем по порту (REALITY)."""
    out_uuid = candidate["uuid"].strip().lower()
    by_uuid: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    if out_uuid:
        for view in views:
            for client in view["clients"]:
                if _client_uuid(client) == out_uuid:
                    by_uuid.append((view, client))
                    break
    if by_uuid:
        for view, client in by_uuid:
            if _is_reality_view(view) and view["protocol"] in ("vless", ""):
                return view, client
        return by_uuid[0]
    out_port = candidate["port"]
    if out_port is not None:
        for view in views:
            if not _is_reality_view(view):
                continue
            if view["protocol"] not in ("vless", ""):
                continue
            ports, _source = _expected_ports(view)
            if out_port in ports:
                return view, None
    return None, None


# ── проверка одного каскада ──────────────────────────────────────────────────

def _make_issue(severity: str, check: str, candidate: Dict[str, Any],
                node_name: str, view: Optional[Dict[str, Any]], message: str) -> Dict[str, Any]:
    return {
        "severity": severity,
        "check": check,
        "tag": candidate.get("tag") or "",
        "node_name": node_name,
        "inbound_tag": (view or {}).get("tag", ""),
        "inbound_remark": (view or {}).get("remark", ""),
        "remark": (view or {}).get("remark", ""),
        "message": message,
    }


def _prefix(tag: str, node_name: str, view: Optional[Dict[str, Any]]) -> str:
    base = f"Каскад «{tag or 'без тега'}» → нода «{node_name}»"
    if view is None:
        return base
    label = _inbound_label(view)
    return f"{base} (inbound «{label}»)" if label else base


def _values_text(values: List[str]) -> str:
    return ", ".join(value if value else "«пусто»" for value in values)


def _out_reality_value(reality: Dict[str, Any], key: str) -> Any:
    """Поле клиентской части REALITY у outbound'а (в т.ч. вложенное в settings)."""
    value = reality.get(key)
    if value in (None, ""):
        value = _as_dict(reality.get("settings")).get(key)
    return value


def _norm_flow(value: Any) -> str:
    """flow VLESS к сравнимому виду: «-udp443» — вариант того же vision."""
    text = str(value or "").strip()
    if text == "xtls-rprx-vision-udp443":
        return "xtls-rprx-vision"
    return text


def _check_cascade(candidate: Dict[str, Any], all_views: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    node_ids = {_id_key(node.get("id")) for node in candidate["nodes"]}
    node_ids.discard("")
    views = [view for view in all_views if view["node_id"] in node_ids]
    target, client = _find_target(candidate, views)
    tag = candidate["tag"]
    if target is None:
        node_name = _nodes_label(candidate["nodes"])
        port_text = f", ни с портом {candidate['port']}" if candidate["port"] is not None else ""
        message = (f"Каскад «{tag or 'без тега'}» → нода «{node_name}»: "
                   f"не найден целевой inbound (ни с UUID клиента каскада{port_text})")
        return [_make_issue("warn", "target", candidate, node_name, None, message)]

    target_node = next(
        (node for node in candidate["nodes"] if _id_key(node.get("id")) == target["node_id"]), None)
    node_name = _node_name(target_node) if target_node else _nodes_label(candidate["nodes"])
    prefix = _prefix(tag, node_name, target)
    issues: List[Dict[str, Any]] = []

    def add(severity: str, check: str, message: str) -> None:
        issues.append(_make_issue(severity, check, candidate, node_name, target, message))

    if target["disabled"]:
        add("error", "inbound_enabled", f"{prefix}: inbound выключен в панели (enable=false)")
    if client is not None and _flag_disabled(client):
        add("error", "client_enabled", f"{prefix}: клиент каскада выключен в inbound (enable=false)")

    reality = target["reality"]
    out_reality = candidate["reality"]
    reality_nested = _as_dict(reality.get("settings"))

    # serverName (SNI) должен входить в разрешённые serverNames inbound'а.
    server_names_raw = _as_list(reality.get("serverNames"))
    if not server_names_raw:
        server_names_raw = _as_list(reality_nested.get("serverNames"))
    server_names = [str(name).strip() for name in server_names_raw if str(name).strip()]
    sni = str(_out_reality_value(out_reality, "serverName") or "").strip()
    if server_names:
        if not sni:
            add("error", "sni",
                f"{prefix}: у каскада не задан serverName (inbound разрешает: {_values_text(server_names)})")
        elif sni not in server_names:
            add("error", "sni",
                f"{prefix}: SNI «{sni}» не входит в разрешённые serverNames: {_values_text(server_names)}")

    # publicKey каскада должен совпадать с publicKey inbound'а.
    inbound_pbk = str(reality_nested.get("publicKey") or reality.get("publicKey") or "").strip()
    outbound_pbk = str(_out_reality_value(out_reality, "publicKey") or "").strip()
    if inbound_pbk:
        if not outbound_pbk:
            add("error", "public_key",
                f"{prefix}: у каскада не задан publicKey (inbound его задаёт)")
        elif outbound_pbk != inbound_pbk:
            add("error", "public_key",
                f"{prefix}: publicKey каскада не совпадает с publicKey inbound")

    # shortId должен входить в разрешённые shortIds inbound'а.
    short_ids_raw = _as_list(reality.get("shortIds"))
    if not short_ids_raw:
        short_ids_raw = _as_list(reality_nested.get("shortIds"))
    short_ids = [str(value).strip() for value in short_ids_raw]
    outbound_sid = str(_out_reality_value(out_reality, "shortId") or "").strip()
    if short_ids:
        allowed = {value.lower() for value in short_ids}
        if outbound_sid.lower() not in allowed:
            if outbound_sid:
                add("error", "short_id",
                    f"{prefix}: shortId «{outbound_sid}» не входит в разрешённые shortIds: "
                    f"{_values_text(short_ids)}")
            else:
                add("error", "short_id",
                    f"{prefix}: у каскада не задан shortId (inbound разрешает: {_values_text(short_ids)})")

    # Порт: externalProxy inbound'а, если он есть, иначе port inbound'а.
    expected_ports, port_source = _expected_ports(target)
    out_port = candidate["port"]
    if out_port is None:
        add("error", "port", f"{prefix}: у каскада не задан порт")
    elif not expected_ports:
        add("warn", "port", f"{prefix}: не удалось определить порт inbound — проверьте вручную")
    elif out_port not in expected_ports:
        expected_text = ", ".join(str(port) for port in sorted(set(expected_ports)))
        kind = "externalProxy inbound" if port_source == "externalProxy" else "inbound"
        add("error", "port",
            f"{prefix}: порт каскада {out_port} не совпадает с портом {kind}: {expected_text}")

    # UUID каскада должен быть среди клиентов inbound'а.
    if not candidate["uuid"]:
        add("error", "uuid", f"{prefix}: у каскада не задан UUID клиента")
    elif client is None:
        add("error", "uuid",
            f"{prefix}: UUID клиента каскада не найден среди клиентов inbound")

    # flow сравниваем, только когда он задан и у клиента inbound'а, и у каскада:
    # пустой flow — не расхождение (у части конфигураций его просто не указывают).
    if client is not None:
        client_flow = _norm_flow(client.get("flow"))
        out_flow = _norm_flow(candidate["flow"])
        if client_flow and out_flow and client_flow != out_flow:
            add("error", "flow",
                f"{prefix}: flow каскада «{out_flow}» не совпадает "
                f"с flow клиента inbound «{client_flow}»")

    return issues


def _analyze(live_config: Any, inbounds: Any, nodes: Any
             ) -> Tuple[List[Dict[str, Any]], int]:
    candidates = _cascade_candidates(live_config, nodes)
    views = [_inbound_view(inbound) for inbound in _as_list(inbounds) if isinstance(inbound, dict)]
    issues: List[Dict[str, Any]] = []
    for candidate in candidates:
        try:
            issues.extend(_check_cascade(candidate, views))
        except Exception as e:  # noqa: BLE001
            logger.debug("Каскад «%s» не проверен: %s", candidate.get("tag"), e)
            node_name = _nodes_label(candidate.get("nodes") or [])
            message = (f"Каскад «{candidate.get('tag') or 'без тега'}» → нода «{node_name}»: "
                       "не удалось разобрать настройки каскада")
            issues.append(_make_issue("warn", "parse", candidate, node_name, None, message))
    return issues, len(candidates)


def analyze_cascades(live_config: Dict[str, Any], inbounds: List[Dict[str, Any]],
                     nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Список проблем по каскадам. Пустой список — каскады согласованы или их нет."""
    issues, _checked = _analyze(live_config, inbounds, nodes)
    return issues


# ── строка для «Диагностики» ─────────────────────────────────────────────────

def _truncate(text: str, limit: int = DETAIL_LIMIT) -> str:
    text = str(text or "")
    if len(text) <= limit:
        return text
    cut = text[: max(0, limit - 1)]
    pos = cut.rfind("; ")
    if pos >= limit // 2:
        cut = cut[:pos]
    return cut.rstrip(" ;,.") + "…"


def _join_messages(issues: List[Dict[str, Any]], limit: int = DETAIL_LIMIT) -> str:
    messages = [str(item.get("message") or "").strip() for item in issues]
    return _truncate("; ".join(message for message in messages if message), limit)


def cascade_check_from(issues: List[Dict[str, Any]], checked: int) -> Check:
    """Строка проверки «Каскады» по списку проблем и числу проверенных каскадов."""
    try:
        count = int(checked)
    except (TypeError, ValueError):
        count = 0
    if count <= 0:
        return ("⚪", TITLE, "каскадных outbound'ов нет")
    items = [item for item in (issues or []) if isinstance(item, dict)]
    errors = [item for item in items if item.get("severity") == "error"]
    warnings = [item for item in items if item.get("severity") == "warn"]
    if errors:
        return ("🔴", TITLE, _join_messages(errors + warnings))
    if warnings:
        return ("⚠️", TITLE, _join_messages(warnings))
    return ("✅", TITLE, f"проверено каскадов: {count} — настройки согласованы")


# ── сетевая часть ────────────────────────────────────────────────────────────

def _is_unsupported(exc: BaseException) -> bool:
    """Эндпоинт/метод не поддерживается панелью (404 / «Метод не найден»)."""
    text = str(exc).lower()
    return "404" in text or "метод не найден" in text or "not found" in text


def _live_config(result: Any) -> Dict[str, Any]:
    """Достаёт Xray-конфиг из ответа getConfigJson (obj может быть JSON-строкой)."""
    obj = result
    if isinstance(obj, str):
        try:
            obj = json.loads(obj)
        except (TypeError, ValueError):
            raise _ConfigError("панель вернула некорректный Xray-конфиг")
    if isinstance(obj, dict) and "obj" in obj:
        obj = obj.get("obj")
    elif isinstance(obj, dict) and "outbounds" not in obj:
        raise _ConfigError("панель не вернула Xray-конфиг")
    if isinstance(obj, str):
        try:
            obj = json.loads(obj)
        except (TypeError, ValueError):
            raise _ConfigError("панель вернула некорректный Xray-конфиг")
    if not isinstance(obj, dict):
        raise _ConfigError("панель не вернула Xray-конфиг")
    return obj


def _short_failure(exc: BaseException) -> str:
    """Короткий текст ошибки без адресов — для строки «не удалось проверить»."""
    if isinstance(exc, _ConfigError):
        return str(exc)
    try:
        from bot.services.system_health import _hide_addresses, _short_error
        return _hide_addresses(_short_error(exc))
    except Exception:  # noqa: BLE001
        return type(exc).__name__


async def _process_server(server: Dict[str, Any], timeout: float = REQUEST_TIMEOUT) -> Dict[str, Any]:
    """Читает конфиг, ноды и inbound'ы одной панели. Возвращает статус проверки."""
    from bot.services.vpn_api import get_client
    try:
        client = await get_client(server["id"])
        try:
            result = await asyncio.wait_for(client._request("GET", CONFIG_ENDPOINT), timeout)
        except Exception as e:  # noqa: BLE001
            if _is_unsupported(e):
                return {"status": "unsupported"}
            raise
        live = _live_config(result)
        get_nodes = getattr(client, "get_nodes", None)
        if not callable(get_nodes):
            return {"status": "unsupported"}
        nodes = await asyncio.wait_for(get_nodes(), timeout)
        inbounds = await asyncio.wait_for(client.get_inbounds(include_ignored=True), timeout)
    except Exception as e:  # noqa: BLE001
        if _is_unsupported(e):
            return {"status": "unsupported"}
        return {"status": "error", "error": _short_failure(e)}
    try:
        issues, checked = _analyze(live, inbounds, nodes)
    except Exception as e:  # noqa: BLE001
        return {"status": "error", "error": _short_failure(e)}
    return {"status": "ok", "issues": issues, "checked": checked}


async def check_cascades() -> Check:
    """Проверяет каскады на всех активных панелях. Никогда не бросает исключений."""
    from database.requests import get_all_servers
    try:
        servers = [server for server in (get_all_servers() or [])
                   if isinstance(server, dict) and server.get("is_active")]
    except Exception as e:  # noqa: BLE001
        return ("⚠️", TITLE, f"не удалось проверить: {_short_failure(e)}")
    if not servers:
        return ("⚪", TITLE, "нет активных серверов")

    # Серверы «в ремонте» (failover) не проверяем — как и панели в диагностике,
    # чтобы не слать тревоги, пока админ сам перевёл подписки на резерв.
    try:
        from bot.services.failover import is_down
    except Exception:  # noqa: BLE001
        is_down = None
    checkable: List[Dict[str, Any]] = []
    for server in servers:
        try:
            if is_down is not None and is_down(server.get("id")):
                continue
        except Exception:  # noqa: BLE001
            pass
        checkable.append(server)
    if not checkable:
        return ("⚪", TITLE, "серверы в ремонте — проверка отложена")

    results = await asyncio.gather(
        *(_process_server(server) for server in checkable), return_exceptions=True)
    issues: List[Dict[str, Any]] = []
    checked = 0
    errors: List[str] = []
    unsupported = 0
    for result in results:
        if isinstance(result, BaseException):
            errors.append(_short_failure(result))
            continue
        if not isinstance(result, dict):
            continue
        status = result.get("status")
        if status == "ok":
            issues.extend(item for item in (result.get("issues") or []) if isinstance(item, dict))
            checked += int(result.get("checked") or 0)
        elif status == "unsupported":
            unsupported += 1
        else:
            errors.append(str(result.get("error") or "неизвестная ошибка"))
    errors = list(dict.fromkeys(errors))

    has_error = any(item.get("severity") == "error" for item in issues)
    if has_error:
        icon, title, detail = cascade_check_from(issues, checked)
        if errors:
            detail = _truncate(f"{detail}; не удалось проверить: {errors[0]}")
        return icon, title, detail
    if errors:
        text = f"не удалось проверить: {errors[0]}"
        if len(errors) > 1:
            text += f" (и ещё {len(errors) - 1})"
        if issues:
            text += "; " + _join_messages(issues)
        return ("⚠️", TITLE, _truncate(text))
    if unsupported and not checked:
        return ("⚪", TITLE, "панель не отдаёт Xray-конфиг")
    return cascade_check_from(issues, checked)
