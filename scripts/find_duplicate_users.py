#!/usr/bin/env python3
"""Поиск дубликатов пользователей между Telegram, сайтом и Android-приложением.

Скрипт только ЧИТАЕТ базу/дамп: не меняет записи, не печатает ключи, пароли и
токены. Ищет одного и того же человека по всем доступным признакам сразу:

  * Telegram-ID, username;
  * номер телефона (нормализованный);
  * email;
  * HWID/device-хеш Android-клиента;
  * IP-адрес (только как слабый признак, с ограничением по числу пользователей);
  * внутренние связи site_account / служебный user_id / panel_email.

Признаки объединяются транзитивно (через union-find): если аккаунт сайта и
Telegram-пользователь светятся одним телефоном, а Third аккаунт — тем же
устройством, все трое попадают в один кластер.

Запуск из папки бота:

    python3 scripts/find_duplicate_users.py                       # своя БД
    python3 scripts/find_duplicate_users.py /path/to/vpn_bot.db   # SQLite-дамп
    python3 scripts/find_duplicate_users.py dump.sql.gz --out dup.csv --json dup.json

Обычная привязка Telegram-пользователя к его сайт-аккаунту (один telegram_id)
не считается дубликатом — это отдельный статус «связь», скрытый по умолчанию.
Показать его можно через --include-links.

Файл .sql / .sql.gz загружается во временную in-memory базу и не изменяется.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import os
import re
import sqlite3
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

SOURCE_TELEGRAM = "telegram"
SOURCE_SITE = "site"
SOURCE_ANDROID = "android"
SOURCE_SERVICE = "service"  # служебная «заглушка» для сайт-аккаунта
REAL_SOURCES = (SOURCE_TELEGRAM, SOURCE_SITE, SOURCE_ANDROID)

# Вес признака: 3 — надёжный, 2 — косвенная связь, 1 — шум (нужна ручная проверка)
KEY_WEIGHT: Dict[str, int] = {
    "phone": 3,
    "email": 3,
    "telegram": 3,
    "device": 3,
    "site_account": 2,
    "service_user": 2,
    "panel_email": 2,
    "ip": 1,
    "username": 1,
    "order": 1,
}
WEAK_KEYS = {"ip", "username", "order"}

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
ANDROID_PLATFORMS = {"android", "happ", "mobile", "ios"}


# ---------------------------------------------------------------------------
# Нормализация
# ---------------------------------------------------------------------------
def normalize_phone(raw: Any) -> Optional[str]:
    digits = re.sub(r"\D", "", str(raw or ""))
    if not digits:
        return None
    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    elif len(digits) == 10:
        digits = "7" + digits
    if len(digits) < 10 or len(digits) > 12:
        return None
    return digits


def normalize_email(raw: Any) -> Optional[str]:
    value = str(raw or "").strip().lower()
    return value if EMAIL_RE.match(value) else None


def normalize_simple(raw: Any) -> Optional[str]:
    value = str(raw or "").strip().lower()
    return value or None


def normalize_ip(raw: Any) -> Optional[str]:
    value = str(raw or "").strip()
    if not value or value.lower() in {"unknown", "none", "null", "-"}:
        return None
    return value


# ---------------------------------------------------------------------------
# Сущности
# ---------------------------------------------------------------------------
@dataclass
class Entity:
    uid: int
    sources: Set[str]
    ref: str
    primary: str = ""
    keys: Set[Tuple[str, str]] = field(default_factory=set)
    details: str = ""

    def add(self, kind: str, value: Any) -> None:
        if value is not None and str(value) != "":
            self.keys.add((kind, str(value)))

    def keys_of(self, kind: str) -> Set[str]:
        return {v for k, v in self.keys if k == kind}


class Collector:
    """Собирает сущности и связи из всех известных таблиц БД."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.entities: List[Entity] = []
        self.by_user: Dict[int, int] = {}
        self.by_telegram: Dict[int, int] = {}
        self.by_site: Dict[int, int] = {}
        self.email_to_entities: Dict[str, Set[int]] = defaultdict(set)

    # -- служебные ---------------------------------------------------------
    def tables(self) -> Set[str]:
        return {
            row[0]
            for row in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }

    def cols(self, table: str) -> Set[str]:
        try:
            return {row[1] for row in self.conn.execute("PRAGMA table_info(%s)" % table)}
        except sqlite3.Error:
            return set()

    def rows(self, table: str, columns: Iterable[str] = ("*",)) -> List[sqlite3.Row]:
        if table not in self.tables():
            return []
        try:
            return list(self.conn.execute("SELECT %s FROM %s" % (", ".join(columns), table)))
        except sqlite3.Error as exc:
            print("  ! пропуск таблицы %s: %s" % (table, exc), file=sys.stderr)
            return []

    def new_entity(self, sources: Iterable[str], ref: str, details: str = "") -> Entity:
        source_list = list(sources)
        entity = Entity(
            uid=len(self.entities),
            sources=set(source_list),
            ref=ref,
            primary=source_list[0] if source_list else "",
            details=details,
        )
        self.entities.append(entity)
        return entity

    def user_entity(self, user_id: int) -> Optional[Entity]:
        uid = self.by_user.get(int(user_id))
        return self.entities[uid] if uid is not None else None

    def telegram_entity(self, telegram_id: int) -> Optional[Entity]:
        uid = self.by_telegram.get(int(telegram_id))
        return self.entities[uid] if uid is not None else None

    def site_entity(self, site_id: int) -> Optional[Entity]:
        uid = self.by_site.get(int(site_id))
        return self.entities[uid] if uid is not None else None

    # -- основные таблицы --------------------------------------------------
    def collect_users(self) -> None:
        rows = self.rows("users")
        for row in rows:
            tid = row["telegram_id"] if "telegram_id" in row.keys() else None
            platform = str(row["platform"] or "").lower() if "platform" in row.keys() else ""
            from_app = bool(row["from_app"]) if "from_app" in row.keys() else False
            username = str(row["username"] or "") if "username" in row.keys() else ""

            if platform in {"web", "site"} or (tid is not None and int(tid) < 0):
                sources = {SOURCE_SERVICE}
            elif platform in ANDROID_PLATFORMS or from_app:
                sources = {SOURCE_ANDROID}
            else:
                sources = {SOURCE_TELEGRAM}

            ref = "users#%s" % row["id"]
            details = "tg=%s, platform=%s%s" % (tid or "-", platform or "-", ", app" if from_app else "")
            entity = self.new_entity(sources, ref, details)
            if tid is not None and int(tid) > 0:
                entity.add("telegram", int(tid))
                self.by_telegram[int(tid)] = entity.uid
            if username and not username.startswith("site_"):
                entity.add("username", username.lstrip("@"))
            self.by_user[int(row["id"])] = entity.uid

    def collect_site_accounts(self) -> None:
        rows = self.rows("site_accounts")
        for row in rows:
            entity = self.new_entity(
                {SOURCE_SITE},
                "site#%s" % row["id"],
                "provider=%s" % (row["provider"] if "provider" in row.keys() else "?"),
            )
            entity.add("site_account", row["id"])
            if "email" in row.keys():
                email = normalize_email(row["email"])
                if email:
                    entity.add("email", email)
                    self.email_to_entities[email].add(entity.uid)
            if "phone" in row.keys():
                entity.add("phone", normalize_phone(row["phone"]))
            if "telegram_id" in row.keys() and row["telegram_id"]:
                entity.add("telegram", int(row["telegram_id"]))
            if "provider_user_id" in row.keys():
                provider = str(row["provider"] or "")
                value = normalize_email(row["provider_user_id"]) if provider == "email" else None
                if value:
                    entity.add("email", value)
                    self.email_to_entities[value].add(entity.uid)
            if "placeholder_user_id" in row.keys() and row["placeholder_user_id"]:
                entity.add("service_user", row["placeholder_user_id"])
            self.by_site[int(row["id"])] = entity.uid

    def collect_keys(self) -> None:
        if "vpn_keys" not in self.tables():
            return
        for row in self.rows("vpn_keys", ("user_id", "panel_email")):
            entity = self.user_entity(row["user_id"]) if row["user_id"] is not None else None
            email = normalize_simple(row["panel_email"])
            if email:
                entity.add("panel_email", email) if entity else None
                # panel_email из панели 3x-ui: user_<tg-id> или произвольная почта
                self.email_to_entities[email].add(entity.uid) if entity else None
                real = normalize_email(email)
                if real and entity:
                    entity.add("email", real)
                    self.email_to_entities[real].add(entity.uid)

    def collect_phones(self) -> None:
        if "trial_verified_phones" not in self.tables():
            return
        for row in self.rows("trial_verified_phones"):
            phone = normalize_phone(row["phone_normalized"] if "phone_normalized" in row.keys() else None)
            if not phone:
                continue
            tg = row["telegram_id"] if "telegram_id" in row.keys() else None
            site = row["site_account_id"] if "site_account_id" in row.keys() else None
            entity = self.telegram_entity(int(tg)) if tg else self.site_entity(int(site)) if site else None
            if entity:
                entity.add("phone", phone)

    def collect_devices(self) -> None:
        if "trial_devices" in self.tables():
            for row in self.rows("trial_devices"):
                device = normalize_simple(row["hwid_hash"])
                entity = self.user_entity(row["user_id"]) if "user_id" in row.keys() and row["user_id"] else None
                if device and entity:
                    entity.add("device", device)
                    entity.sources.add(SOURCE_ANDROID if "happ" in str(row["client"] or "").lower()
                                       else str(row["client"] or "").lower())
        if "trial_device_blocks" in self.tables():
            for row in self.rows("trial_device_blocks"):
                device = normalize_simple(row["hwid_hash"])
                for column in ("user_id", "owner_user_id"):
                    if column in row.keys() and row[column] and device:
                        entity = self.user_entity(row[column])
                        if entity:
                            entity.add("device", device)

    def collect_purchases(self) -> None:
        if "anonymous_purchases" not in self.tables():
            return
        for row in self.rows("anonymous_purchases"):
            platform = str(row["platform"] or "").lower() if "platform" in row.keys() else ""
            from_app = bool(row["from_app"]) if "from_app" in row.keys() else False
            if not (from_app or platform in ANDROID_PLATFORMS):
                continue
            entity = None
            if "site_account_id" in row.keys() and row["site_account_id"]:
                entity = self.site_entity(int(row["site_account_id"]))
            if entity is None and "claimed_by_telegram_id" in row.keys() and row["claimed_by_telegram_id"]:
                entity = self.telegram_entity(int(row["claimed_by_telegram_id"]))
            if entity is None and "placeholder_user_id" in row.keys() and row["placeholder_user_id"]:
                entity = self.user_entity(int(row["placeholder_user_id"]))
            if entity is None:
                entity = self.new_entity({SOURCE_ANDROID}, "app-order#%s" % row["id"])
            entity.sources.add(SOURCE_ANDROID)
            if "order_id" in row.keys():
                entity.add("order", row["order_id"])

    def collect_claim_identities(self) -> None:
        """trial_claims / trial_abuse_events — уже размеченные личности по каналам."""
        kind_map = {
            "telegram": "telegram",
            "telegram_id": "telegram",
            "phone": "phone",
            "email": "email",
            "device": "device",
            "site_account": "site_account",
        }
        channel_map = {"bot": SOURCE_TELEGRAM, "site": SOURCE_SITE, "app": SOURCE_ANDROID}
        # Индекс признаков: без него на большом дампе получится O(claims × users).
        key_index: Dict[Tuple[str, str], Set[int]] = defaultdict(set)
        for entity in self.entities:
            for key in entity.keys:
                key_index[key].add(entity.uid)
        for table in ("trial_claims", "trial_abuse_events"):
            for row in self.rows(table):
                if "identity_kind" not in row.keys() or "identity_value" not in row.keys():
                    continue
                kind = kind_map.get(str(row["identity_kind"] or "").lower())
                if not kind:
                    continue
                value = str(row["identity_value"] or "")
                if kind == "phone":
                    value = normalize_phone(value) or value
                elif kind in ("email", "telegram"):
                    value = normalize_email(value) if kind == "email" else normalize_simple(value) or value
                else:
                    value = normalize_simple(value) or value
                channel = str(row["channel"] or "")
                source = channel_map.get(channel)
                if channel.startswith("device:") or channel.startswith("happ"):
                    source = SOURCE_ANDROID

                # Найдём сущность, у которой уже есть этот признак, и пометим канал.
                candidates = [self.entities[uid] for uid in key_index.get((kind, value), set())]
                for entity in candidates:
                    if source:
                        entity.sources.add(source)
                    if table == "trial_abuse_events":
                        entity.add("ip", normalize_ip(row["ip"] if "ip" in row.keys() else None))
                if not candidates and source:
                    entity = self.new_entity({source}, "%s:%s=%s" % (table, row["identity_kind"], value))
                    entity.add(kind, value)
                    key_index[(kind, value)].add(entity.uid)
                    if table == "trial_abuse_events":
                        entity.add("ip", normalize_ip(row["ip"] if "ip" in row.keys() else None))

    def collect_ips(self) -> None:
        if "license_activations" in self.tables():
            for row in self.rows("license_activations"):
                ip = normalize_ip(row["last_ip"] if "last_ip" in row.keys() else None)
                owner = row["owner_id"] if "owner_id" in row.keys() else None
                entity = self.user_entity(int(owner)) if owner else None
                if entity and ip:
                    entity.add("ip", ip)

        # detected_duplicate_pairs: пары bot_email/manual_email с общими IP панели
        if "detected_duplicate_pairs" not in self.tables():
            return
        for row in self.rows("detected_duplicate_pairs"):
            try:
                payload = json.loads(row["shared_ips"] or "[]")
            except (TypeError, ValueError):
                payload = []
            if isinstance(payload, dict):
                payload = list(payload.values())
            ips = {
                normalize_ip(item.get("ip") if isinstance(item, dict) else item)
                for item in payload
            }
            ips.discard(None)
            emails = {normalize_simple(row["bot_email"]), normalize_simple(row["manual_email"])}
            for email in emails:
                for uid in self.email_to_entities.get(email or "", set()):
                    for ip in ips:
                        self.entities[uid].add("ip", ip)

    def collect(self) -> List[Entity]:
        self.collect_users()
        self.collect_site_accounts()
        self.collect_keys()
        self.collect_phones()
        self.collect_devices()
        self.collect_purchases()
        self.collect_claim_identities()
        self.collect_ips()
        return self.entities


# ---------------------------------------------------------------------------
# Кластеризация
# ---------------------------------------------------------------------------
class UnionFind:
    def __init__(self, size: int) -> None:
        self.parent = list(range(size))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def cluster_entities(entities: List[Entity], weak_limit: int) -> List[List[Entity]]:
    by_key: Dict[Tuple[str, str], List[int]] = defaultdict(list)
    for entity in entities:
        for key in entity.keys:
            by_key[key].append(entity.uid)

    uf = UnionFind(len(entities))
    for (kind, value), uids in by_key.items():
        if len(uids) < 2:
            continue
        if kind in WEAK_KEYS and len(uids) > weak_limit:
            continue  # слишком «популярный» IP/username почти наверняка совпадение NAT
        first = uids[0]
        for uid in uids[1:]:
            uf.union(first, uid)

    groups: Dict[int, List[Entity]] = defaultdict(list)
    for entity in entities:
        groups[uf.find(entity.uid)].append(entity)
    return [group for group in groups.values() if len(group) > 1]


def cluster_report(group: List[Entity]) -> Dict[str, Any]:
    key_members: Dict[Tuple[str, str], Set[int]] = defaultdict(set)
    for entity in group:
        for key in entity.keys:
            key_members[key].add(entity.uid)

    # Признак считается общим только если он есть минимум у двух сущностей.
    shared = {key: members for key, members in key_members.items() if len(members) > 1}
    real = [e for e in group if e.sources & set(REAL_SOURCES)]
    sources = sorted({e.primary for e in real if e.primary in REAL_SOURCES})

    matched: List[Dict[str, Any]] = []
    signals: List[int] = []
    for (kind, value), members in shared.items():
        entities = [e for e in group if e.uid in members]
        # Две записи одного канала с общим признаком — уже дубликат.
        per_source = defaultdict(int)
        for entity in entities:
            if entity.primary in REAL_SOURCES:
                per_source[entity.primary] += 1
        same_source = any(count > 1 for count in per_source.values())

        # Каноническая связь Telegram <-> сайт — нормальная привязка,
        # если только она не дублируется внутри одного канала.
        link_keys = {"telegram", "site_account", "service_user", "panel_email"}
        identity_keys = {"phone", "email", "device"}
        link_values = [{v for k, v in e.keys if k in link_keys} for e in entities]
        common_link = set.intersection(*link_values) if link_values else set()
        if kind in link_keys:
            is_signal = same_source
        elif kind in identity_keys:
            is_signal = same_source or not common_link
        else:  # ip, username, order — слабые признаки
            is_signal = True

        weight = KEY_WEIGHT.get(kind, 1)
        if is_signal:
            signals.append(weight)
        matched.append({
            "kind": kind,
            "value": value,
            "users": len(members),
            "signal": is_signal,
        })
    matched.sort(key=lambda item: (not item["signal"], -KEY_WEIGHT.get(item["kind"], 1), item["kind"]))

    if signals:
        best = max(signals)
        confidence = "высокая" if best >= 3 else "средняя" if best == 2 else "низкая"
        status = "дубликат" if best >= 2 else "возможный дубликат"
    else:
        confidence = "—"
        status = "связь"  # нормальная привязка Telegram-пользователя к сайт-аккаунту

    values: Dict[str, Set[str]] = defaultdict(set)
    for entity in group:
        for kind, value in entity.keys:
            values[kind].add(value)
    return {
        "status": status,
        "confidence": confidence,
        "sources": sources,
        "entities": [{"ref": e.ref, "sources": sorted(e.sources), "details": e.details} for e in group],
        "real_entities": len(real),
        "values": {kind: sorted(vals) for kind, vals in sorted(values.items())},
        "matched": matched,
    }


# ---------------------------------------------------------------------------
# Вывод
# ---------------------------------------------------------------------------
def mask(kind: str, value: str) -> str:
    if kind == "phone" and len(value) >= 6:
        return value[:2] + "*" * (len(value) - 5) + value[-3:]
    if kind == "email" and "@" in value:
        name, domain = value.split("@", 1)
        return (name[:2] + "***") + "@" + domain
    if kind == "device" and len(value) > 12:
        return value[:8] + "..."
    if kind == "ip":
        parts = value.split(".")
        return ".".join(parts[:2] + ["*", "*"]) if len(parts) == 4 else value[:6] + "..."
    return value


def short(value: str, limit: int = 42) -> str:
    return value if len(value) <= limit else value[: limit - 1] + "…"


def print_report(reports: List[Dict[str, Any]], no_mask: bool) -> None:
    if not reports:
        print("\nДубликатов не найдено.")
        return
    print("\nНайденные кластеры:")
    for number, report in enumerate(reports, 1):
        print("\n%d) %s | уверенность: %s | источники: %s" % (
            number, report["status"], report["confidence"], ", ".join(report["sources"]) or "—"
        ))
        for entity in report["entities"]:
            print("   - %s [%s] %s" % (
                entity["ref"], ", ".join(entity["sources"]), entity["details"]
            ))
        reasons = [item for item in report["matched"] if item["signal"]][:6]
        for item in reasons:
            value = item["value"] if no_mask else mask(item["kind"], item["value"])
            print("   * %s = %s (%d пользователей)" % (item["kind"], short(value), item["users"]))
        if len(report["matched"]) > len(reasons):
            print("   * … и ещё %d совпадений" % (len(report["matched"]) - len(reasons)))


CSV_FIELDS = [
    "cluster", "status", "confidence", "sources", "entities",
    "telegram_ids", "phones", "emails", "devices", "ips", "matched_keys",
]


def write_csv(path: Path, reports: List[Dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for number, report in enumerate(reports, 1):
            values = report["values"]
            writer.writerow({
                "cluster": number,
                "status": report["status"],
                "confidence": report["confidence"],
                "sources": "|".join(report["sources"]),
                "entities": "; ".join(
                    "%s[%s]" % (e["ref"], "|".join(e["sources"])) for e in report["entities"]
                ),
                "telegram_ids": "|".join(values.get("telegram", [])),
                "phones": "|".join(values.get("phone", [])),
                "emails": "|".join(values.get("email", [])),
                "devices": "|".join(values.get("device", [])),
                "ips": "|".join(values.get("ip", [])),
                "matched_keys": "; ".join(
                    "%s=%s" % (item["kind"], item["value"]) for item in report["matched"]
                ),
            })


def write_json(path: Path, reports: List[Dict[str, Any]]) -> None:
    path.write_text(
        json.dumps({"clusters": reports}, ensure_ascii=False, indent=2), encoding="utf-8"
    )


# ---------------------------------------------------------------------------
# Открытие базы
# ---------------------------------------------------------------------------
def open_database(path: Path) -> sqlite3.Connection:
    if not path.exists():
        raise SystemExit("База не найдена: %s" % path)

    if path.suffix.lower() in {".sql", ".gz"} or path.name.endswith(".sql.gz"):
        if path.suffix.lower() == ".gz":
            text = gzip.open(path, "rt", encoding="utf-8", errors="replace").read()
        else:
            text = path.read_text(encoding="utf-8", errors="replace")
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(text)
        return conn

    uri = path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def default_db_path() -> Path:
    override = os.environ.get("ECLIPSE_DB_PATH")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[1] / "database" / "vpn_bot.db"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("db", nargs="?", type=Path, help="путь к SQLite-дампу или .sql/.sql.gz")
    parser.add_argument("--out", type=Path, help="записать отчёт в CSV")
    parser.add_argument("--json", type=Path, help="записать отчёт в JSON")
    parser.add_argument("--include-same-source", action="store_true",
                        help="показывать дубликаты внутри одного канала (по умолчанию только между каналами)")
    parser.add_argument("--ip-max-users", type=int, default=5,
                        help="не связывать по IP, если один адрес встречается у большего числа пользователей (по умолчанию 5)")
    parser.add_argument("--include-links", action="store_true",
                        help="показывать и обычную привязку Telegram-пользователя к сайт-аккаунту")
    parser.add_argument("--no-mask", action="store_true", help="не маскировать значения в консоли")
    args = parser.parse_args()

    path = args.db or default_db_path()
    conn = open_database(path)
    try:
        entities = Collector(conn).collect()
        groups = cluster_entities(entities, args.ip_max_users)
        reports = []
        for group in groups:
            report = cluster_report(group)
            if report["real_entities"] < 2:
                continue
            if not args.include_links and report["status"] == "связь":
                continue
            if not args.include_same_source and len(report["sources"]) < 2:
                continue
            reports.append(report)
        order = {"высокая": 0, "средняя": 1, "низкая": 2, "—": 3}
        reports.sort(key=lambda r: (order.get(r["confidence"], 4), r["sources"]))

        print("База: %s" % path)
        print("Сущностей: %d | кластеров: %d | отчётов: %d" % (
            len(entities), len(groups), len(reports)
        ))
        print_report(reports, args.no_mask)
        if args.out:
            write_csv(args.out, reports)
            print("\nCSV: %s" % args.out)
        if args.json:
            write_json(args.json, reports)
            print("JSON: %s" % args.json)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
