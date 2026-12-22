# Инструменты агентства

Служебные скрипты и сервисы, которые помогают вести рекламу клиентов. Каждый лежит в своей папке и ставится по своему `INSTALL.md`.

| Инструмент | Что делает | Установка | Тесты |
|---|---|---|---|
| bot | Telegram-бот управляющего: принимает задачи от владельца, передаёт их Claude и агентам | [bot/INSTALL.md](bot/INSTALL.md) | `cd tools/bot && python3 -m unittest test_bot` |
| bridge | Собирает сводки и файлы для ведущего из данных metaguard и переписки клиентов | [bridge/INSTALL.md](bridge/INSTALL.md) | `cd tools/bridge && python3 -m unittest discover -s tests -t .` |
| asr | Расшифровка голосовых сообщений клиентов в текст | [asr/INSTALL.md](asr/INSTALL.md) | `cd tools/asr && python3 -m unittest test_asr_new` |
| metaguard | Раз в сутки читает данные кабинетов Meta (только чтение) и пишет отчёт | [metaguard/INSTALL.md](metaguard/INSTALL.md) | `cd tools/metaguard && python3 -m unittest discover -s tests -t .` |
| tgads | Сбор и правка объявлений Telegram Ads по правилам, с журналом и режимом пробного прогона | [tgads/INSTALL.md](tgads/INSTALL.md) | `cd tools/tgads && python3 -m pytest -q` (нужны pytest, playwright и Chromium для него) |
| metaexec | Исполнение действий в кабинетах Meta (v0, запись в кабинеты выключена по умолчанию; запись только по приёмке) | [metaexec/INSTALL.md](metaexec/INSTALL.md) | `cd tools/metaexec && python3 -m unittest discover -s tests -t .` |
| metacollect | Сбор данных по кабинетам Meta (только чтение) | [metacollect/INSTALL.md](metacollect/INSTALL.md) | `cd tools/metacollect && python3 -m unittest test_meta_collect` |
| ms365-write | Запись в таблицы и документы Microsoft 365 | в работе | в работе |

Перед публикацией репозитория: `tools/check-public.sh <файл со списком запретных слов> [--history]`. Список слов хранится вне репозитория.
