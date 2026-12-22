# Управляющий: установка

Нужно: Python 3.12, Claude Code (путь в CLAUDE_BIN), Telegram-бот (токен от BotFather).

1. Папка состояния: `export BOT_HOME=~/honor-bot` (по умолчанию так же). Создать `$BOT_HOME/work`.
2. Токен: `$BOT_HOME/token`, права 600, одна строка.
3. Правила для Claude: скопировать `CLAUDE.md` в `$BOT_HOME/work/CLAUDE.md`.
4. Код привязки: `$BOT_HOME/pair_code`, одна строка, случайная строка (например `openssl rand -hex 8`).
5. Запуск: `python3 bot.py` (лучше systemd user-сервис). Если другой экземпляр уже работает, выйдет тихо с кодом 0.
6. В Telegram владельцу: `/start <код>`. Ответ «На связи» = привязка готова. Код удалится сам.

Команды в чате: `/new` забыть разговор, `/status` занят или свободен, `/stop` остановить текущий запуск.

Исходящие: положить `.txt` в `$BOT_HOME/outbox/`, бот отправит владельцу и переложит в `outbox/sent/`.

Тесты: `cd <папка с bot.py> && python3 -m unittest -v test_bot`.

## Переменные окружения

- `CLAUDE_BIN`: путь к Claude Code. Если не задан, берётся `claude` из PATH.
- `PAPERCLIP_COMPANY_ID`: ID компании в Paperclip (для `PAPERCLIP.md` и `bin/pc`).
- `NODE_BIN`: папка с node, которая добавляется в PATH для `bin/pc` (нужна, если paperclipai стоит не в PATH). Можно не задавать.
- `PAPERCLIP_API_BASE`: адрес API Paperclip, по умолчанию `http://127.0.0.1:3100`.
- `ASR_PYTHON`: python для `bin/slushat` (распознавание голосовых), по умолчанию `$HOME/asr/venv/bin/python`.
