# Как помочь проекту

Спасибо, что хотите улучшить ECLIPSE Unlimited VPN.

- **Нашли ошибку** — создайте issue по шаблону «Сообщить об ошибке» и приложите версию бота (тег релиза) и фрагмент лога без токенов и ключей.
- **Есть идея** — issue «Предложить функцию»: опишите задачу, а не только решение.
- **Хотите прислать код** — откройте issue и обсудите изменение до pull request. Небольшие pull request с понятным описанием проверяются быстрее.
- **Уязвимости** — не в публичные issue, см. [SECURITY.md](SECURITY.md).

Платные функции и лицензия описаны в [LICENSING.md](LICENSING.md). Изменения, обходящие лицензию, не принимаются.

## Локальная разработка

Окружение — **Python 3.12**, как на проде и в CI. На Windows:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

На Linux/macOS:

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
```

`requirements-dev.txt` подключает `requirements.txt` и dev-инструменты: `tiktoken` (оценка токенов AI-запроса), `pytest`, `ruff`, `shellcheck-py` (тот же shellcheck, что в CI). Для прод-сервера dev-пакеты не нужны — там ставится только `requirements.txt`.

Полезные команды (из корня репозитория):

```powershell
# тесты (нужен dummy-токен, реальные секреты не требуются)
$env:SUPPORT_API_TOKEN = "dummy_ci"
.\.venv\Scripts\python.exe -m unittest tests.test_core tests.test_ai_budget tests.test_ai_eval tests.test_cascade_check tests.test_smoke_check

# аудит проекта
.\.venv\Scripts\python.exe scripts\audit_sweep.py

# проверка набора AI-eval без запросов к модели
.\.venv\Scripts\python.exe scripts\ai_eval.py --dry-run

# линтер и shellcheck
.\.venv\Scripts\ruff.exe check --select F,E9 <файлы>
.\.venv\Scripts\shellcheck.exe -S error <скрипты>
```

`secrets.env` и прод-ключи в репозиторий не коммитятся. Полный прогон `scripts/ai_eval.py` и smoke-тест запускаются на сервере, где работает AI-сервис; локально достаточно `--dry-run` и юнит-тестов.
