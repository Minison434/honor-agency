# Сторонние программы

Программы, которые использует система. Код компонентов входит в репозиторий (`agents/`, `tools/`). Сами программы, которые ставит установщик, в репозиторий не входят. Лицензии проверены 22.12.2026 по указанным страницам. У программ бывают вложенные компоненты со своими лицензиями.

## Программы, которые ставит установщик

| Программа | Для чего | Лицензия |
|---|---|---|
| Paperclip (npm `paperclipai`) | Доска задач и оркестрация агентов | [MIT](https://github.com/paperclipai/paperclip/blob/master/LICENSE) |
| Claude Code | CLI, через который запускаются агенты и Управляющий | Не открытый: [все права у Anthropic, действуют её условия](https://github.com/anthropics/claude-code/blob/main/LICENSE.md) |
| Playwright для Python 1.66.1 | Браузерная работа с Telegram Ads | [Apache-2.0](https://github.com/microsoft/playwright-python/blob/main/LICENSE) |
| playwright-core 1.66.1 (npm) | Браузерная работа с Microsoft 365 | [Apache-2.0](https://github.com/microsoft/playwright/blob/main/LICENSE) |
| Chromium | Браузер для Playwright | [BSD-3-Clause](https://chromium.googlesource.com/chromium/src/+/main/LICENSE) |
| faster-whisper | Расшифровка голоса | [MIT](https://github.com/SYSTRAN/faster-whisper/blob/master/LICENSE) |
| Модель large-v3-turbo | Модель для faster-whisper | MIT: [оригинал](https://huggingface.co/openai/whisper-large-v3-turbo), [конвертация](https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo) |
| NumPy | Подготовка звука для распознавания | [BSD-3-Clause](https://github.com/numpy/numpy/blob/main/LICENSE.txt) |
| ffmpeg | Перекодирование голосовых | [LGPL 2.1 или новее; с некоторыми частями GPL 2 или новее](https://ffmpeg.org/legal.html), зависит от сборки |
| Python 3.12 | Сторож, сводка, бот, запись | [PSF License Version 2](https://docs.python.org/3.12/license.html) |
| PostgreSQL 18 (по желанию) | Проверка дампа базы в `tools/backup`; берётся из установки Paperclip или системы | [PostgreSQL License](https://www.postgresql.org/about/licence/) |
| Node.js | Paperclip и запись в Microsoft 365 | [MIT](https://github.com/nodejs/node/blob/main/LICENSE) |
| MCP-сервер meta-ads на 127.0.0.1:8765 | Инструмент Управляющего для Meta | Не подтверждено: программа сервера не входит в репозиторий и не названа |

## Программы для тестов (tgads)

Нужны только для тестов. Лицензии взяты из метаданных установленных пакетов.

| Программа | Версия | Лицензия |
|---|---|---|
| pytest | 9.2.0 | MIT |
| pytest-xdist | 3.9.0 | MIT |
| pluggy | 1.7.0 | MIT |
| iniconfig | 2.3.1 | MIT |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |
| pygments | 2.21.0 | BSD-2-Clause |
| execnet | 2.1.2 | MIT |
| greenlet | 3.5.6 | MIT AND PSF-2.0 |
| tzdata | 2026.6 | Apache-2.0 |
| pip | 24.0 | MIT |

## Внешние сервисы (не программы)

- Meta Graph API и Meta Ads Manager.
- Telegram Bot API и BotFather.
- Telegram Ads (веб-кабинет).
- Microsoft 365: Excel в браузере и Planner.
- Anthropic API и подписка Claude.

Условия использования этих сервисов определяет их владелец. Читайте их на официальных страницах.

## Башня (`tower/`)

Библиотеки, модели людей и шрифты, которые лежат внутри репозитория: [tower/THIRD-PARTY.md](tower/THIRD-PARTY.md).
