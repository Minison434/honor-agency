# honor-bridge: установка

## Что это
Берёт данные, которые пишет metaguard (`/opt/honor/metaguard-data/<дата>/`), и переписку клиентов из `/srv/honor-inbox/<клиент>/`, собирает по ним файлы для ведущего.
Только чтение исходников. Пишет только в `guard/` каждого клиента, в `/srv/honor-inbox/_svodka/` и в папку состояния. Наружу ничего не шлёт.

Примеры в этом файле и в `config.example.json` вымышленные: клиенты `stretch`, `coffee`, `bikes`, `school`, `bakery`, `9primers`, люди `Manager` и `AGENCYHEAD`.

## 0. Конфиг
Скопировать `config.example.json` в `config.json` и заполнить: клиенты, сроки, авторы, пути. Файл `config.json` не коммитить (он в `.gitignore`).

## 1. Копирование файлов
Если копируем повторно, сначала сохранить свой `config.json`:
```
sudo cp /opt/honor/honor-bridge/config.json /opt/honor/honor-bridge-config.keep.json
```
Копирование:
```
sudo mkdir -p /opt/honor/honor-bridge && sudo cp -r <папка проекта>/. /opt/honor/honor-bridge/ && sudo chown -R honor:honor /opt/honor/honor-bridge
```
После повторного копирования вернуть свой конфиг:
```
sudo cp /opt/honor/honor-bridge-config.keep.json /opt/honor/honor-bridge/config.json && sudo chown honor:honor /opt/honor/honor-bridge/config.json
```
ВНИМАНИЕ: не возвращать старый `config.json` целиком, если в нем нет новых ключей. Взять `config.example.json` из репозитория и перенести в новый файл свои правки (клиенты, сроки, авторы, пути).

## 2. Папки (ОБЯЗАТЕЛЬНО)
Файлы клиентов идут в их `out_dir`. По умолчанию это `/srv/honor-inbox/<клиент>/guard`. Если `out_dir` указывает в `_svodka` (например `/srv/honor-inbox/_svodka/<клиент>`), папка `guard` для этого клиента не нужна: bridge сам создаст `_svodka/<клиент>/`. Владелец папок в inbox root, поэтому honor туда не пишет.
Создать руками папки для клиентов по умолчанию и для `_svodka`:
```
sudo install -d -o honor -g honor -m 755 /srv/honor-inbox/stretch/guard
sudo install -d -o honor -g honor -m 755 /srv/honor-inbox/coffee/guard
sudo install -d -o honor -g honor -m 755 /srv/honor-inbox/bikes/guard
sudo install -d -o honor -g honor -m 755 /srv/honor-inbox/bakery/guard
sudo install -d -o honor -g honor -m 755 /srv/honor-inbox/_svodka
```
Список папок зависит от своего `config.json`: создавать `guard` только для клиентов, у которых нет `out_dir` в `_svodka`.
Папка состояния:
```
sudo -u honor mkdir -p /opt/honor/honor-bridge-data
```

## 3. Тесты
От пользователя `honor`:
```
sudo -u honor sh -c 'cd /opt/honor/honor-bridge && timeout 300 python3 -B -m unittest discover -s tests -t .'
```
Должно быть `OK`. Не `OK` - дальше не идти.

## 4. Пробный запуск
```
sudo -u honor /usr/bin/python3 /opt/honor/honor-bridge/run.py --config /opt/honor/honor-bridge/config.json
```
В выводе одна строка: `honor-bridge: клиентов N, ошибок M`.
Проверка сводки:
```
sudo -u operator cat /srv/honor-inbox/_svodka/segodnya.md
```

## 5. Включение после metaguard
Код metaguard лежит в папке `tools/metaguard` этого репозитория. Ставится по разделам «Копирование файлов» и «Обновление установки» его INSTALL.md С СОХРАНЕНИЕМ своего `/opt/honor/metaguard/config.json` (сохранить до копирования, вернуть после копирования, как в разделе 1 этого файла).
Тесты metaguard от honor (по его INSTALL.md, раздел «Тесты»):
```
sudo -u honor sh -c 'cd /opt/honor/metaguard && timeout 300 python3 -m unittest discover -s tests -t .'
```
Должно быть `OK`. Не `OK` - дальше не идти.
В сохранённый `/opt/honor/metaguard/config.json` добавить ключ:
```
"after_run": ["/usr/bin/python3", "/opt/honor/honor-bridge/run.py", "--config", "/opt/honor/honor-bridge/config.json"]
```
Таймер metaguard срабатывает по расписанию из `systemd/metaguard.timer`. Если машина была выключена, пропущенный запуск догонит таймер (`Persistent=true`).
Проверка:
```
sudo systemctl start metaguard.service
journalctl -u metaguard -n 20
```
В журнале должна быть строка `honor-bridge: клиентов N, ошибок M`.

## Коды выхода
- `0` - всё собрано;
- `1` - настоящая ошибка: шаг, чтение или запись упали (файлы записаны там, где получилось, ошибки в `segodnya.md`, раздел «Ошибки сбора»). Нет чатов, csv, asr или клиента в данных сторожа - это не ошибка, код `0`;
- `2` - ошибка config (файлов нет, в stderr короткое сообщение).

## Настройка config.json
- `our_authors` - наши имена в переписке (их сообщения не считаются просьбами). Пример: `["Manager", "AGENCYHEAD"]`.
- `our_nicks` - необязательно, наш ник для обращения `@ник` (без учёта регистра). Пример: `["AGENCYHEAD"]`. Без ключа фильтр обращения по нику не действует.
- `work_words` - необязательно, слова о работе (подстрока, без учёта регистра): сообщение с таким словом считается обращённым к нам. Без ключа фильтр не действует.
- `ignore_authors` - служебные отправители, их не учитываем. Пример: `["AutoBot |Notifications|", "Сервис опросов"]`.
- `keep_words` - необязательно, список строк: слова, которые очистка текста (`sanitize`) не вырезает, даже если они похожи на пароль или токен. Сравнение без учёта регистра. Пример: `["9Primers"]`. Без ключа, при пустом списке или неверном типе (не список строк) такие слова вырезаются.
- `sroki` - ручные сроки. Два варианта:
```
{"client": "stretch", "text": "отчёт за месяц", "date": "2026-12-20"}
{"client": "bikes", "text": "оплата", "day_of_month": 5}
```
`day_of_month` повторяется каждый месяц в горизонте `sroki_days`.
- `lookback_hours` - окно просьб (48). `waiting_days` - окно просьб со статусом «ждёт ответа», в днях (7; не короче `lookback_hours`). `sroki_lookback_days` - глубина поиска сроков в переписке (45). `sroki_days` - горизонт сроков (14). `stale_hours` - порог «старых данных» (26). `deviation_pct` - порог отклонения в % (30).
- `asr_dir` - необязательно, в репозитории `/srv/honor-inbox/_asr`. Расшифровки голосовых: `<asr_dir>/<имя чата>/<id>.txt`, где имя чата - имя папки чата, id - имя голосового файла до первого `_`. Нет папки - не ошибка. Не читается - ошибка шага просьб. Расшифровка попадает в текст просьбы и срока.
- `clients` - список:
  - `key` (папка клиента в inbox), `mode` (как пишем в сводке);
  - `out_dir` - необязательно, куда пишем файлы клиента (абсолютный путь; относительный - от `inbox_dir`). По умолчанию `inbox_dir/<key>/guard`;
  - `extra_reports` - `[{"path", "name"}]`, копия в `out_dir/<name>`;
  - `fb_page_transitions` - `true`, если у клиента есть переходы на страницу Facebook для цифр;
  - `extra_chats` - необязательно, список путей `chat.md` (абсолютные или от `inbox_dir`), добавляются к чатам клиента. Имя чата - имя папки. Файла нет или не читается - ошибка шага просьб, свои чаты всё равно обрабатываются;
  - `mention_chats` - необязательно, список имён папок чатов клиента (например `["school_smm"]`). В таких чатах сообщение без обращения к нам (нет `@ник` из `our_nicks`, нет ответа на наше, нет слова из `work_words`) попадает в раздел `prosby.md` «Переписка без обращения к нам» и в сводку только счётчиком «без обращения к нам»; в ждущие и «остальные» не идёт. Другие чаты не фильтруются;
  - `keywords` - необязательно, слова-ключи клиента. Общий чат (один файл у двух и более клиентов): запись без этих слов (подстрока, без учёта регистра) и голосовое без текста помечаются `[проект уточнить]`, ничего не выбрасывается. Пример: `["кофейн", "кава", "coffee"]`, `["bikes", "велосип"]`.

Пример клиента с общим чатом:
```
{"key": "bikes", "mode": "запускает СММ клиента", "extra_chats": ["/srv/honor-inbox/coffee/telegram/smm/chat.md"], "keywords": ["bikes", "велосип"]}
```

## Выходные файлы
В `out_dir` каждого клиента (по умолчанию `/srv/honor-inbox/<клиент>/guard/`):
- `trevogi.md` - тревоги: новые, продолжаются, не проверены, ушли;
- `cifry.md` - цифры по периодам, таблица;
- `prosby.md` - просьбы клиента за `lookback_hours`, ждущие ответа - за `waiting_days`. Основной список - просьбы (со статусом ответа). Ниже, если есть: раздел «## Переписка без обращения к нам» (чаты из `mention_chats`, не к нам) и раздел «## Не похоже на просьбу (ответа не ждём)» (ждущие сообщения без признаков просьбы, см. `has_ask` в `prosby.py`). В этих разделах статус ответа не пишется;
- `tgads.txt` и другие из `extra_reports` - копии отчётов.

В `/srv/honor-inbox/_svodka/`:
- `segodnya.md` - сводка на день, не больше 40 строк. У каждого клиента в заголовке путь к его `out_dir`. Строка «НЕ ПРОВЕРЕНО: причина; причина» значит, что этот клиент не проверен: упал шаг (тревоги, отчёт, цифры, просьбы, сроки, запись файла), нет данных сторожа, клиента нет в данных сторожа, сторож собрал не всё, свежие данные сторожа не читаются. Такие строки не теряются даже при обрезке. «без новостей» - только когда проверено и новостей нет;
- `sroki.md` - сроки на `sroki_days` дней;
- папки клиентов с `out_dir` в `_svodka` (например `school/`) - файлы этих клиентов.

## Откат
Сначала убрать ключ `after_run` из `/opt/honor/metaguard/config.json` (остальной config.json не трогать):
```
sudo -u honor python3 -I -c 'import json; p="/opt/honor/metaguard/config.json"; c=json.load(open(p, encoding="utf-8")); c.pop("after_run", None); json.dump(c, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)'
```
Потом удалить файлы bridge:
```
sudo rm -rf /opt/honor/honor-bridge /opt/honor/honor-bridge-data /srv/honor-inbox/_svodka /srv/honor-inbox/*/guard
```
Путь `/srv/honor-inbox/_svodka` удаляет и `segodnya.md`, и `sroki.md`, и папки клиентов с `out_dir` в `_svodka` (их файлы пишет bridge). Папку `/srv/honor-inbox/_asr` (расшифровки) это не касается, её не трогать.

Код metaguard с хуком без ключа `after_run` ведёт себя как раньше, откатывать его не обязательно.
