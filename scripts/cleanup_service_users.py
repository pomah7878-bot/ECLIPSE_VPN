#!/usr/bin/env python3
"""Поиск и безопасное слияние служебных users-дубликатов.

Служебные пользователи — это users с telegram_id < 0 (site_*, anon_*, app_*).
Если сайт-аккаунт уже привязан к Telegram, его служебный двойник вливается
в реального пользователя: переносятся ключи, платежи, покупки, баланс и
история. Пустые служебные записи без ссылок удаляются.

По умолчанию — только показать. Для изменений: --apply
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database.connection import get_db
from database.db_accounts import merge_placeholder_user_into, _USER_REF_COLUMNS, _TG_REF_COLUMNS


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="выполнить изменения")
    args = parser.parse_args()

    merged = deleted = skipped = 0
    with get_db() as conn:
        linked = conn.execute(
            """SELECT sa.id AS account_id, sa.telegram_id, sa.placeholder_user_id,
                      u.id AS real_user_id
               FROM site_accounts sa
               JOIN users u ON u.telegram_id = sa.telegram_id
               WHERE sa.telegram_id IS NOT NULL
                 AND sa.placeholder_user_id IS NOT NULL
               ORDER BY sa.id"""
        ).fetchall()
        print(f"Сайт-аккаунты с Telegram и служебным дубликатом: {len(linked)}")
        for row in linked:
            print(
                f"  site_account={row['account_id']} tg={row['telegram_id']} "
                f"placeholder={row['placeholder_user_id']} -> user={row['real_user_id']}"
            )
            if args.apply:
                if merge_placeholder_user_into(conn, int(row["placeholder_user_id"]), int(row["real_user_id"])):
                    merged += 1
                else:
                    skipped += 1

        # Полностью пустые служебные записи без сайт-аккаунта и истории.
        candidates = conn.execute(
            """SELECT u.id, u.telegram_id, u.username
               FROM users u
               WHERE u.telegram_id < 0
                 AND (u.username LIKE 'site_%' OR u.username LIKE 'anon_%' OR u.username LIKE 'app_%')
                 AND NOT EXISTS (
                     SELECT 1 FROM site_accounts sa WHERE sa.placeholder_user_id = u.id
                 )
               ORDER BY u.id"""
        ).fetchall()
        print(f"Служебные записи без сайт-аккаунта: {len(candidates)}")
        for row in candidates:
            refs = 0
            checks = list(_USER_REF_COLUMNS) + [
                ("anonymous_purchases", "placeholder_user_id"),
                ("site_accounts", "placeholder_user_id"),
                ("referral_stats", "referrer_id"),
                ("referral_stats", "referral_id"),
            ]
            for table, column in checks:
                try:
                    refs += conn.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE {column} = ?", (row["id"],)
                    ).fetchone()[0]
                except Exception:
                    pass
            # Отрицательный telegram_id тоже мог попасть в реестры.
            for table, column in _TG_REF_COLUMNS:
                try:
                    refs += conn.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE {column} = ?", (row["telegram_id"],)
                    ).fetchone()[0]
                except Exception:
                    pass
            if refs:
                print(f"  user={row['id']} {row['username']} — есть история ({refs}), не трогаем")
                skipped += 1
            else:
                print(f"  user={row['id']} {row['username']} — пустая, можно удалить")
                if args.apply:
                    conn.execute("DELETE FROM users WHERE id = ? AND telegram_id < 0", (row["id"],))
                    deleted += 1

    mode = "ПРИМЕНЕНО" if args.apply else "DRY-RUN (добавьте --apply)"
    print(f"\n{mode}: слито={merged}, удалено пустых={deleted}, пропущено={skipped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
