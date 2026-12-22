# meta_collect: сбор выгрузок Meta Ads

## Что делает

Собирает данные рекламных кабинетов Meta (Graph API v23.0): кампании, адсеты, объявления, креативы, daily-инсайты, журнал действий, диалоги страницы (если у клиента задан handle).

Инструмент только читает. Все запросы GET, кроме одного: POST на создание async-отчёта insights (`POST /act_<id>/insights`). Он нужен, чтобы Meta посчитала отчёт, и больше ничего не меняет. Удаления и правок в кабинете нет.

## Установка

1. Нужен Python 3. Внешних пакетов нет, только стандартная библиотека.
2. Скопировать `config.example.json` в `config.json` и заполнить:
   - `clients`: словарь клиентов. Ключ - имя клиента (оно же папка в выгрузке). Поля: `act` (id рекламного кабинета вида `act_<цифры>`), `handle` (username страницы или `null`), `observe_only` (`true`, если без страниц и диалогов), `chunked_acts` и `acts` (для клиента с несколькими кабинетами).
   - `token_alert_client`: имя клиента, в чью строку пишется предупреждение про протухший токен.
   - `config.json` в git не попадает (есть в `.gitignore`).
3. Положить токен одной строкой в файл `~/meta.token` (или в `META_TOKEN_FILE`). Права токена: для кабинетов (campaigns, adsets, ads, insights, activities) нужно `ads_read`. Для страниц и диалогов (`me/accounts`, `<page>/conversations`, `<conv>/messages`) нужны права на страницу: `pages_show_list`, `pages_read_engagement`, `pages_messaging` или `instagram_manage_messages`. Без них кабинеты не читаются. Права на файл: `chmod 600`.

## Переменные окружения

- `META_CONFIG` - путь к конфигу. По умолчанию `config.json` рядом со скриптом.
- `META_TOKEN_FILE` - файл токена. По умолчанию `~/meta.token`.
- `META_OUT_ROOT` - корень выгрузок. По умолчанию `/srv/honor-inbox`.
- `META_LOG_FILE` - лог. По умолчанию `~/meta_collect.log`.
- `META_STATUS_FILE` - файл статусов для входящих. По умолчанию `/srv/honor-inbox/inbox_status.txt`.

## Запуск

```
python3 meta_collect.py
python3 meta_collect.py --only stretch,coffee
```

Коды выхода:
- `0` - всё собрано.
- `3` - собрано не всё (бюджет времени или лимит Meta). Следующий запуск продолжит с места остановки.
- `1` - токен не прочитан или ничего не собрано.
- `2` - нет `config.json` или он неверный. Ничего не собирается, в stderr написано, что не так.

## Тесты

```
python3 -m unittest test_meta_collect
```

Тесты без сети. Клиенты в них вымышленные, из `config.example.json`.

## Что получается на выходе

В `OUT_ROOT/<клиент>/meta/`:
- `structure/` - кампании, адсеты, объявления;
- `creatives/` - креативы;
- `insights/days/` - daily-инсайты, по одному JSON на день;
- `pages/` и `conversations/` - страница и диалоги (только если задан handle);
- `activities.csv` и `activities.jsonl` - журнал действий кабинета, `activities_state.json` - курсор для следующего запуска;
- кабинеты из `acts` лежат в подпапках `meta/<act_id>/`.

В `META_STATUS_FILE` попадают две строки: про протухший токен (для клиента из `token_alert_client`) и про незавершённый прогон.
