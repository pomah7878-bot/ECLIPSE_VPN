# Надёжное обновление подписок Happ/INCY

## Почему ломалось

1. Публичный subscription-URL панели (`https://panel...:43076/...`) может быть
   недоступен с сервера бота (таймаут/файрвол), хотя API-порт панели открыт.
2. `aiohttp` автоматически распаковывает gzip/br-тело, но заголовок
   `Content-Encoding` пробрасывался клиенту. Happ/INCY пытались распаковать
   уже распакованное тело и показывали ошибку обновления подписки.

## Что теперь работает

- `handle_happ_subscription()` сначала получает ссылки через API 3x-ui:
  `/panel/api/clients/subLinks/{sub_id}` (профиль `clients_api`, 3x-ui 3.1+).
- Публичный subscription-URL используется только как fallback.
- `Content-Encoding`, `Content-Length`, `Transfer-Encoding` и ещё несколько
  заголовков больше не пробрасываются (`bot/utils/subscription_upstream.py`).
- Логика получения через API вынесена в
  `bot/services/subscription_fetch.py` и покрыта тестами
  `tests/test_subscription_hotfix.py`.
- При недоступности панели отдаётся последняя рабочая подписка из кэша.

## Диагностика

```bash
cd /root/EclipseVPN
./venv/bin/python scripts/check_happ_subscription.py <sub_id> --app happ
./venv/bin/python scripts/check_happ_subscription.py <sub_id> --app incy
```

Ожидаемо:

- `HTTP: 200`;
- `content-encoding` отсутствует;
- `content-type: text/plain; charset=utf-8`;
- тело непустое (`links=True` или `base64=True`).

Если 502 — смотреть:

```bash
tail -n 200 logs/bot.log | grep -i handle_happ_subscription
```

Типовые причины:

- API панели недоступен;
- панель не поддерживает `clients/subLinks` (тогда нужен публичный порт);
- публичный subscription-порт закрыт файрволом для сервера бота;
- клиент удалён с панели / HWID-лимит.
