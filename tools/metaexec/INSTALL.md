# metaexec: установка и работа

## Что это
Исполняет принятые предложения изменений в кабинетах Meta Ads (Graph API) и откатывает их. Запуск руками, без таймера и автозапуска (v0).

Всегда запрещено (проверяется в коде, не включается конфигом):
- включение показа (activate, enable, unpause, set_status);
- удаление и архивация (delete, archive);
- платежи и биллинг (payment, billing);
- роли и доступы (role);
- пиксели (pixel);
- создание объявлений (create_ad).

Откат паузы тоже запрещён: пауза включается и выключается вручную. Пауза доступна только для объектов, созданных нами, и только из статуса ACTIVE.

## 1. Установка
1. Отдельный пользователь Linux `metaexec` (не тот, под которым работают агенты):
```
sudo useradd -m metaexec
```
2. Код в `/srv/metaexec/metaexec`. Папка и файлы принадлежат `metaexec`, права 700 на папку.
При повторном копировании кода сначала сохранить свой config.json, после копирования вернуть его и снова выставить владельца и права 600. `data/` и журнал (`journal.jsonl` и голова `journal.head`) при копировании не трогать и никогда не удалять.
```
sudo mkdir -p /srv/metaexec && sudo cp /srv/metaexec/metaexec/config.json /srv/metaexec/config.keep.json
sudo mkdir -p /srv/metaexec/metaexec && sudo cp -r <папка проекта>/. /srv/metaexec/metaexec/ && sudo chown -R metaexec:metaexec /srv/metaexec/metaexec && sudo chmod 700 /srv/metaexec/metaexec
sudo cp /srv/metaexec/config.keep.json /srv/metaexec/metaexec/config.json && sudo chown metaexec:metaexec /srv/metaexec/metaexec/config.json && sudo chmod 600 /srv/metaexec/metaexec/config.json
```
При первой установке шаг с `config.keep.json` пропустить (файла ещё нет).
3. Конфиг из шаблона. В репозитории лежит `config.example.json` с вымышленными данными (клиенты, кабинеты, ID). Он не рабочий и не предназначен для запуска как есть. Рабочий `config.json` создаётся копией шаблона и заполняется своими значениями:
```
sudo -u metaexec cp /srv/metaexec/metaexec/config.example.json /srv/metaexec/metaexec/config.json
```
Потом открыть `config.json` и заменить клиентов, кабинеты (`act_<цифры>`), защищённые объекты и значения `paperclip_company_id` и `paperclip_teamlead_id`. `live` оставить `false`. Файл `config.json` в git не попадает (указан в `.gitignore`): настоящие значения в репозиторий не коммитить.
4. `config.json` и папка `data/` (журнал `data/journal.jsonl` и голова `data/journal.head`) доступны на запись только `metaexec`. Токен: `/srv/metaexec/meta.token`, права 600, владелец `metaexec`. Токен в командах и отчётах не выводить.
```
sudo chown metaexec:metaexec /srv/metaexec/metaexec/config.json && sudo chmod 600 /srv/metaexec/metaexec/config.json
sudo -u metaexec mkdir -p /srv/metaexec/metaexec/data && sudo chmod 700 /srv/metaexec/metaexec/data
sudo chown metaexec:metaexec /srv/metaexec/meta.token && sudo chmod 600 /srv/metaexec/meta.token
```
5. Папка для файлов предложений: `/srv/metaexec/inbox/`. Файл предложения, `activities.csv` и `expect.json` должны читаться пользователем `metaexec` и указываться полными путями (например `/srv/metaexec/inbox/proposal.json`). Права на запись в inbox - только у тех, кто принимает предложения (Тимлид, владелец); `metaexec` пишет в inbox только читает.
6. Тесты от `metaexec`:
```
sudo -u metaexec sh -c 'cd /srv/metaexec/metaexec && timeout 300 python3 -m unittest discover -s tests -t .'
```
Должно быть `OK`. Не `OK` - дальше не идти.

## 2. Config
Файл `config.json` (копия `config.example.json`). Верхний уровень: лишние и отсутствующие обязательные ключи = отказ. Обязательные: `api_version`, `live`, `allow_budget`, `daily_limit`, `daily_create_limit`, `data_dir`, `approvers`, `clients`. Необязательные: `paperclip_company_id` и `paperclip_teamlead_id`.
- `live` и `allow_budget` остаются `false`, пока владелец не скажет «да» письменно.
- `approvers` - кто может принять предложение: `["teamlead","owner"]`. `teamlead` - приёмка через Paperclip (`--paperclip-key-file`), `owner` - вход владельца в терминале (`--owner-ok`). Без `"teamlead"` путь Paperclip отказывает; без `"owner"` отказывает `--owner-ok`.
- `paperclip_company_id` и `paperclip_teamlead_id` - строки вида UUID (`xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`): ID компании в Paperclip и ID агента Тимлида. Они нужны приёмке через Paperclip: если любого из них нет или он пустой, приёмка через `--paperclip-key-file` отказывает до любого запроса к Paperclip. Ключ `paperclip_*` с другим видом значения (не UUID, `null`, число) = отказ при загрузке конфига. Значения берутся из своего Paperclip и вписываются в `config.json` руками. Из переменных окружения и аргументов команды они не читаются.
- `daily_limit` - сколько новых действий в день на кабинет; `daily_create_limit` - сколько создающих (create_campaign, create_adset, copy_adset).
- `data_dir` - относительный путь считается от папки config.json.

Блок `clients.<ключ>`. Обязательные ключи: `account` (act_<цифры>), `mode` (`full` или `watch_only`; `watch_only` - только чтение), `protected`, `etalon_create_adsets`, `etalon_copy_adsets`, `budget_caps`, `preflight` (может быть `{}`). Необязательные: `max_adset_budget`, `create_rules`.
- `protected` - список `{"name": ..., "id": ...}`. Защищённое не трогаем. Если `id` задан, он главный; иначе ищем по имени. `id` - строка цифр или пустая строка (пустая = не вписан). Живой запуск с незаполненным `id` откажет. Id берём из вывода dry-run: он печатает найденные объекты с таким именем. Пример записи: `{"name": "<имя защищённого>", "id": "<id>"}`.
- `etalon_create_adsets` - список id групп-эталонов для `create_adset`. `etalon_copy_adsets` - список id групп-источников для `copy_adset`. В шаблоне оба пустые: создание и копия откажут, пока список не заполнен. Пустой `etalon_copy_adsets` = копия выключена.
- `budget_caps` - объект `{"<id объекта>": <целое больше 0>}`, потолок бюджета по id. В шаблоне пустой: бюджетные действия откажут.
- `max_adset_budget` - целое больше 0, потолок `daily_budget` новой группы. Без него создание и копия групп отказывают.
- `create_rules` - правила создания и копии групп. Если блок есть, все семь ключей обязательны, лишние = отказ. Без блока создание и копия групп отказывают.
- `preflight` - ожидания для проверки групп: `domain`, `path`, `utm`, `banned_interests`, `event`, `pixel_id`, `age_min`, `age_max`, `genders`, `countries`. Все ключи необязательны, лишние = отказ.

Шаблон блока `create_rules` (числа подставляет человек, в примере не выдумываем):
```text
"max_adset_budget": <число>,
"create_rules": {
  "age_min": <число>,
  "age_max": <число>,
  "countries": ["<код страны из двух заглавных букв>", ...],
  "pixel_ids": ["<цифры пикселя>", ...],
  "events": ["<событие>", ...],
  "require_pixel": true или false,
  "banned_interests": ["<слово>", ...]
}
```
- `countries` - непустой список; `pixel_ids` - список строк из цифр; `events` - список строк; `require_pixel` - только true или false; `banned_interests` - список строк.

## 3. Файл предложения
JSON-объект, лишние ключи = отказ. Поля: `id` (A-Za-z0-9._-, до 60 символов), `client`, `account`, `created` (ISO с часовым поясом), `author`, `issue` (задача Paperclip вида `HON-<цифры>`, обязательна), `accepted` (необязательно: null, отсутствует или объект `{"by", "at"}`; на решение НЕ влияет), `reason`, `expected`, `actions` (от 1 до 20).

Пример (переименование группы):
```json
{
  "id": "stretch-2026-01-15-01",
  "client": "stretch",
  "account": "act_000000000000001",
  "created": "2026-01-15T10:00:00+00:00",
  "author": "claude-agent",
  "issue": "HON-42",
  "accepted": null,
  "reason": "Переименовать паузную группу под новое название кампании",
  "expected": "Название группы меняется, показ не включается",
  "actions": [
    {"type": "rename", "object": "adset", "object_id": "120000000000001",
     "from": "Старое название", "to": "Новое название"}
  ]
}
```

Типы действий (поля строго по списку):
- `rename` (object: campaign, adset или ad; object_id, from, to): `from` должен совпасть с текущим именем;
- `pause` (object: campaign или adset; object_id): только из ACTIVE, только для объектов, созданных нами;
- `budget` (object: campaign или adset; object_id, from, to): только при `allow_budget: true` и в пределах `budget_caps`; `from` должен совпасть с текущим бюджетом; изменение не больше 20%; не чаще раза в 3 дня на объект;
- `create_campaign` (name, objective);
- `create_adset` (name, campaign_id, etalon_adset_id): эталон из `etalon_create_adsets`;
- `copy_adset` (name, source_adset_id, campaign_id): источник из `etalon_copy_adsets`.

Создаваемые объекты (`create_campaign`, `create_adset`, `copy_adset`) всегда появляются в статусе PAUSED и получают в имя метку ` [mx <action_id> <первые 8 символов sha256>]`, например `Новая группа [mx p1#1 3fa1c2d4]`. Метка остаётся в имени навсегда: по ней metaexec находит свои объекты после обрыва. При сравнении имён (занято ли) хвост метки не учитывается. Длину имени с меткой не проверяем: если Meta её не примет, будет отказ от Meta.

### Правила создания и копии групп (`create_adset`, `copy_adset`)
Проверяются до любого POST, и заново после создания (чтение из Meta):
- эталон или источник - из своего списка в config; целевая кампания не защищена (protected);
- `targeting_automation` ровно `{advantage_audience: 0}`; `targeting_relaxation_types`, если есть, - объект, каждое значение 0;
- в `targeting` только разрешённые ключи; `publisher_platforms` - непустой список из facebook, instagram, messenger, threads (audience_network нет);
- `age_min` и `age_max` - целые, в рамках `create_rules`;
- гео: только страны из `create_rules.countries`, города, регионы и zip - только в этих странах;
- интересы (включая flexible_spec) не содержат слов из `banned_interests` (правила и preflight);
- `daily_budget` - целое больше 0 и не выше `max_adset_budget`; `lifetime_budget` пусто или 0;
- `promoted_object`: пиксель из `pixel_ids`, событие из `events`; без пикселя при `require_pixel: true` - отказ;
- `billing_event` - IMPRESSIONS, THRUPLAY или LINK_CLICKS; `bid_strategy` - из разрешённых;
- целевая кампания без бюджета на уровне кампании, той же цели (objective), что у эталона; `optimization_goal` допустима для objective;
- гео в ЕС (и связанных территориях): у эталона обязательны `dsa_beneficiary` и `dsa_payor`.

Создание идёт сразу в PAUSED. После создания группа читается заново: совпало ли с планом и проходят ли те же правила. Расхождение = статус «создано с расхождением» (см. раздел 6).

Приёмка (проверяет код, через Paperclip только чтение, GET):
- Задача `issue` (например `HON-42`) - это задача Paperclip, в которой Тимлид принимает предложение. Задача из компании `paperclip_company_id` из config.
- В `description` задачи есть строка (после обрезки пробелов) ровно `metaexec: <client> <proposal id>`, например `metaexec: stretch stretch-2026-01-15-01`. Без неё приёмка не пройдена.
- Задача после одобрения: `identifier` = `issue` предложения, `status` = `done`, `executionState.status` = `completed`, `executionState.lastDecisionOutcome` = `approved`, `executionState.returnAssignee` = `{type: agent, agentId: <исполнитель>}`, исполнитель не Тимлид (`paperclip_teamlead_id`). Поле `assigneeAgentId` не проверяется. Кто принял решение по задаче, API не отдаёт, и код этого не проверяет.
- Комментарии читаются `order=desc`, лимит 500. Список должен идти по `createdAt` по убыванию; признак неполной выборки (`hasMore`, `nextCursor`) или 500 комментариев = отказ.
- Тимлид принимает так: комментарий Тимлида (по `authorAgentId`, равному `paperclip_teamlead_id`), у которого тело целиком (без крайних пробелов) равно строке `принято sha256:<хэш из dry-run>`. Регистр важен. Для предложения с создающим действием (`create_campaign`, `create_adset`, `copy_adset`) строка другая, одной строкой: `принято sha256:<хэш файла> plan:<план sha256 из dry-run>`. Старая строка без `plan:` для таких предложений не принимается (отказ «строка приёмки без plan-hash»). Для простых действий (`rename`, `pause`, `budget`) строка прежняя, `принято sha256:<хэш файла>`. Строка не может быть частью комментария. Удалённый комментарий не считается. Комментарий старше 48 часов не считается. Комментарий не редактировать после отправки: если `updatedAt` позже `createdAt` больше чем на 5 секунд (или `updatedAt` нет / не разбирается), он не считается приёмкой.
- Отзыв: любой более поздний другой комментарий Тимлида в этой задаче отменяет приёмку. «Более поздний» = `createdAt` не раньше приёмки, либо правка `updatedAt` позже приёмки, либо непонятная дата. Отмена действует, даже если комментарий удалён. Точный повтор строки приёмки не отменяет.
- Автор предложения не может быть Тимлидом (по id и по имени, содержащему «teamlead», «team lead», «тимлид»). Исполнитель задачи (`returnAssignee.agentId`) не может быть Тимлидом.
- Поле `accepted` в файле не проверяется и ничего не доказывает.
- Любой непонятный ответ Paperclip (недоступен, HTTP-ошибка, таймаут, битый JSON, неполная выборка комментариев) = отказ до любого запроса к Meta.
- Владелец принимает иначе: `--owner-ok` (см. раздел 4). Агентам этот путь не даётся.

## 4. Команды
Все команды выполняются от `metaexec` из папки кода (см. раздел 8 про вариант без sudo). Пользователь `metaexec` не может зайти в `/srv/metaexec/metaexec` (права 700), поэтому каждая команда запускается через `sh -c 'cd ... && ...'`. Пути к файлу предложения, `activities.csv` и `expect.json` - только полные (см. раздел 1, п. 5).

- Создание журнала (один раз, до первого `--live`; токен и сеть не нужны):
```
sudo -u metaexec sh -c 'cd /srv/metaexec/metaexec && python3 -m metaexec --config config.json journal-init'
```
Создаёт пустые `data/journal.jsonl` и `data/journal.head` (права 600). Если журнал или голова уже есть, команда отказывает. Живой `apply` и живой `rollback` без созданного журнала отказывают до любого запроса к Meta.
Повторно `journal-init` не запускать. Если журнал пропал, обрезан или отказывает «журнал повреждён», это разбирает человек (раздел 6). `journal-init` не чинит журнал и не запускается вслепую.

- Проверка групп (только чтение):
```
sudo -u metaexec sh -c 'cd /srv/metaexec/metaexec && python3 -m metaexec --config config.json --token-file /srv/metaexec/meta.token preflight --client stretch --adset <id> [--adset <id2>] [--expect /srv/metaexec/inbox/expect.json]'
```
Коды: 0 ок; 1 ошибки; 2 есть «не проверено» без ошибок; 3 отказ.
- Сверка выгрузки активности (сеть и токен не нужны):
```
sudo -u metaexec sh -c 'cd /srv/metaexec/metaexec && python3 -m metaexec --config config.json sverka --client stretch --activities /srv/metaexec/inbox/activities.csv [--since 2026-12-01]'
```
Код 1 - есть изменения вне журнала.
- Dry-run исполнения (только план, одни GET):
```
sudo -u metaexec sh -c 'cd /srv/metaexec/metaexec && python3 -m metaexec --config config.json --token-file /srv/metaexec/meta.token apply /srv/metaexec/inbox/proposal.json'
```
С приёмкой через Paperclip (ключ - файл с первым словом, права 600; это не ключ Тимлида):
```
sudo -u metaexec sh -c 'cd /srv/metaexec/metaexec && python3 -m metaexec --config config.json --token-file /srv/metaexec/meta.token apply /srv/metaexec/inbox/proposal.json --paperclip-key-file /srv/metaexec/paperclip.key'
```
Dry-run печатает:
- `sha256` файла, задачу, автора, путь к файлу;
- строку `приёмка: пройдена (...)` или `приёмка: НЕ пройдена: <что не хватает>` (без ключа: `приёмка: не проверялась: нет --paperclip-key-file`). Приёмка НЕ пройдена не останавливает dry-run: план печатается;
- ВСЕГДА id защищённых объектов: имя из config, id, тип (campaign/adset/ad) и фактическое имя в кабинете;
- для каждого создающего действия - полный план: имя, кампания, бюджет, гео, исключения, интересы (включая flexible_spec), аудитории, площадки, позиции, locales, device_platforms, пиксель, цель, billing, bid, DSA, и строка `targeting целиком: <JSON>`;
- `план sha256: <хэш>` - это хэш плана создающих действий. Если создающих действий нет, строки нет.
- строку для приёмки Тимлидом: `принято sha256:<хэш файла> plan:<план sha256>` (печатается целиком, готова к вставке комментарием; только если есть создающие действия).

Записи в журнал dry-run не делает.
- Живое исполнение (делает человек). Берётся `sha256` файла из dry-run - это `--hash`, обязателен с `--live`. Если в предложении есть создающие действия, нужен ещё `--plan-hash` (`план sha256` из dry-run); без него или с другим хэшем отказ до POST. Приёмка обязательна (`--paperclip-key-file` или `--owner-ok`), без неё отказ до любого запроса к Meta:
```
sudo -u metaexec sh -c 'cd /srv/metaexec/metaexec && python3 -m metaexec --config config.json --token-file /srv/metaexec/meta.token apply /srv/metaexec/inbox/proposal.json --live --hash <sha256 файла из dry-run> --plan-hash <план sha256 из dry-run> --paperclip-key-file /srv/metaexec/paperclip.key'
```
`--plan-hash` для предложения без создающих действий не нужен.
С `--live` при создающих действиях план пересчитывается заново и сверяется с `plan:` из строки приёмки. Не совпал = отказ «план изменился после приёмки» до любого POST (это независимо от `--plan-hash`). При первом живом прогоне (до первого POST) в журнал пишется отметка приёмки: общий план и хэш каждого действия. Повтор уже начатого предложения сверяет принятый план с отметкой, а хэш каждого ещё не созданного действия с записанным; не совпало = отказ «план изменился после приёмки» до POST. Нет отметки, а создающие действия начаты = отказ (ручной разбор). Уже созданные действия (доведение) не сверяются.
- Вход владельца (`--owner-ok`): только человек в своём терминале, агентам не даётся. Нужны `--live`, `--hash` и `"owner"` в `approvers`. Команда просит ввести sha256 предложения с клавиатуры (читается из `/dev/tty`); строка должна в точности равняться хэшу файла, иначе отказ. Аргументом или пайпом передать нельзя: stdin и stdout должны быть терминалом.
```
sudo -u metaexec sh -c 'cd /srv/metaexec/metaexec && python3 -m metaexec --config config.json --token-file /srv/metaexec/meta.token apply /srv/metaexec/inbox/proposal.json --live --hash <sha256 файла из dry-run> [--plan-hash <план sha256 из dry-run>] --owner-ok'
```
`--owner-ok` и `--paperclip-key-file` вместе не используются.
Если файл изменился после dry-run, хэш не совпадёт, запуск откажет: снова dry-run. Если изменился эталон или план, `--plan-hash` не совпадёт, запуск откажет: снова dry-run.
- Откат, dry-run:
```
sudo -u metaexec sh -c 'cd /srv/metaexec/metaexec && python3 -m metaexec --config config.json --token-file /srv/metaexec/meta.token rollback p1#1'
```
- Откат, живой (требует созданный журнал, как и живой `apply`):
```
sudo -u metaexec sh -c 'cd /srv/metaexec/metaexec && python3 -m metaexec --config config.json --token-file /srv/metaexec/meta.token rollback p1#1 --live'
```
Action_id - это `<id предложения>#<номер действия>`.
- STOP - стоп для всех:
```
sudo -u metaexec touch /srv/metaexec/metaexec/data/STOP
```
STOP для одного клиента:
```
sudo -u metaexec touch /srv/metaexec/metaexec/data/STOP.stretch
```
Снять - удалить файл:
```
sudo -u metaexec rm /srv/metaexec/metaexec/data/STOP
```
(для клиента - `sudo -u metaexec rm /srv/metaexec/metaexec/data/STOP.stretch`).

Код выхода 3 - отказ или ошибка, текст в stderr строкой `отказ: ...`.

## 5. Порядок первого живого включения
0. Журнал создан: `journal-init` один раз (раздел 4). Проверить, что `data/journal.head` есть.
1. `preflight` и `sverka` (только чтение, команды из раздела 4). Разобрать вывод.
2. Dry-run переименования одной паузной группы клиента stretch (не защищённые объекты): команда `apply` из раздела 4 без `--live`. Записать `sha256` из вывода.
3. Письменное «да» владельца. Приёмка Тимлида в Paperclip (задача `done`, решение `approved`, строка `metaexec: <client> <proposal id>` в описании и комментарий `принято sha256:<хэш>`; для создания и копии - `принято sha256:<хэш> plan:<план>`) или `--owner-ok` владельцем.
4. В `config.json`: `"live": true`.
5. Живое переименование той же группы: `apply ... --live --hash <sha256 из шага 2> --paperclip-key-file <ключ>` (или `--owner-ok`). Для переименования `--plan-hash` не нужен.
6. Проверить в Ads Manager: имя поменялось, статус не изменился (паузная).
7. Откат: `rollback p1#1` (dry-run), потом `rollback p1#1 --live` (команды из раздела 4). Проверить в Ads Manager.
8. ОБЯЗАТЕЛЬНО вернуть `"live": false` отдельным шагом. Это делается и тогда, когда проба или откат не удались; сначала вернуть, потом разбирать.

## 6. Откат и сбои
- `rollback <action_id>` откатывает одно выполненное действие: имя, бюджет. Пауза не откатывается никогда: включать вручную в Ads Manager.
- Если после нашей записи Meta сама поменяла `updated_time` объекта, rollback откажет «объект изменён». Тогда откатывать вручную в Ads Manager.
- Созданные объекты не удаляются: они ставятся на паузу и получают в имя пометку ` [отменено]`. Метка создания (` [mx ...]`) при откате остаётся в имени.
- Откат не ограничен дневным лимитом и 3-дневным окном бюджета.
- «Создано с расхождением» (`diverged`): группа создана (на паузе), но при повторном чтении не совпала с планом или не проходит правила создания (например, другой состав таргетинга, лишний ключ, бюджет). Done не записывается, повтор этого предложения запрещён. Другое предложение не запускается, пока такое создание не закрыто. Порядок: открыть группу в Ads Manager и разобрать вручную, затем закрыть `resolve` (раздел 7). Откат такого действия отказывает.
- Пауза созданного объекта: если созданный объект найден, но не на паузе (или статус не прочитан, GET упал), metaexec сначала ставит ему паузу и проверяет чтением, и только потом пишет `failed`/`unknown`. Паузу ставит только на свой объект (id из журнала или найденный по нашей метке, имя оканчивается меткой); protected, эталоны и источники копии не трогает. Если паузу поставить нельзя или чтение после неё не показывает PAUSED, выводится строка «ПРОВЕРЬ РУКАМИ: группа <id> может быть включена» (для кампании - «кампания <id>»), код выхода не 0. Тогда: открыть объект в Ads Manager и выключить вручную, если он включён.
- «Неизвестно, выполнено ли» (обрыв связи при записи): повторить тот же файл. metaexec сверяет состояние с Meta. Созданный объект он ищет по метке в имени (ровно один, на паузе, в нужной кампании). Правку сверяет по значению. Если однозначно не сходится, пишется событие `unknown` и отказ «неизвестно, ручной разбор». Тогда: посмотреть в Ads Manager, что изменилось; этот файл повторно не запускать (любой повтор откажет до запросов к Meta); откат такого действия невозможен. Повторного создания после обрыва не бывает.
- Отказ «сначала доведите <action_id>»: есть созданный объект, не доведённый до done (например, упало переименование копии). Запустить файл предложения, где есть этот action_id: metaexec доведёт объект без нового создания. Другое предложение, пока он не доведён, не запускается. Если довести нельзя, закрыть вручную: `resolve <action_id>` (раздел 7).
- Лишняя строка или оборванная строка в журнале (отказ «журнал повреждён»). Разбирает ЧЕЛОВЕК командой `journal-repair`, автоматического ремонта нет. Команда принимает только два случая:
  - лишняя целая строка: в файле на одну целую строку больше, чем в голове (`journal.head`); строка принимается в журнал, голова пишется на одну больше;
  - оборванный хвост: последняя строка без перевода строки, целых строк ровно столько, сколько в голове; хвост отрезается, голова не меняется.
  Во всех остальных случаях (цепочка не совпала с головой, строк на другое число, строка не объект) команда отказывает и ничего не меняет.
  Порядок:
  1. СТОП: создать файл `data/STOP` (пустой), чтобы никто не запускал предложения.
  2. Скопировать `data/` в сторону, например `sudo cp -a /srv/metaexec/metaexec/data /var/backups/metaexec-data-$(date +%F)`.
  3. Посмотреть последнюю строку журнала (`sudo -u metaexec tail -n 1 /srv/metaexec/metaexec/data/journal.jsonl`) и соответствующий объект в Ads Manager.
  4. Запускает человек: `sudo -u metaexec sh -c 'cd /srv/metaexec/metaexec && python3 -m metaexec --config config.json journal-repair --reason "..."'`. `--reason` обязателен. Перед изменением команда делает копии `data/journal.jsonl.bak-<stamp>` и `data/journal.head.bak-<stamp>` (права 600, `<stamp>` - время UTC). Если такая копия уже есть, команда отказывает. Команда печатает пути копий и отрезанный или принятый кусок и пишет запись `journal_repair`.
  5. Убрать `data/STOP`. Затем повтор того же файла или `resolve` (раздел 7).
- Повреждённый журнал (отказ «журнал повреждён» или «head удалён», «файл журнала пропал»): не чинить вслепую и `journal-init` не запускать. Голова `data/journal.head` хранит число записей и хэш последней. Если журнал обрезан, дописан мимо metaexec, обнулён или голова пропала, metaexec откажет до любого запроса к Meta. Скопировать `data/journal.jsonl` и `data/journal.head` в сторону, сообщить Тимлиду; разбор делает человек.
- Откат установки: `sudo userdel -r metaexec` удаляет и домашнюю папку пользователя, а вместе с ней и папку кода с журналом `data/journal.jsonl`. Перед удалением обязательно скопировать журнал в место вне `/srv/metaexec`, например `/var/backups/metaexec-journal.jsonl`: `sudo cp /srv/metaexec/metaexec/data/journal.jsonl /var/backups/metaexec-journal.jsonl`. Копия внутри `/srv/metaexec` при удалении тоже пропадёт. В Meta ничего не меняется.

## 7. Ручное закрытие: resolve

Команда `resolve` закрывает застрявшее действие вручную: пишет в журнал `resolved_done` или `resolved_failed`. Сети нет, токен не читается. Применять только в трёх случаях:
- «неизвестно» (`unknown`): обрыв при записи, и metaexec не смог однозначно сверить состояние;
- «сначала доведите <action_id>»: созданный объект не доведён до done, и довести его нельзя (отказ сам пишет «или закройте: resolve»);
- «создано с расхождением» (`diverged`): разобрано в Ads Manager.

Порядок:
1. СНАЧАЛА открыть объект в Ads Manager и посмотреть, что с ним на самом деле: есть ли он, в какой кампании, на какой паузе, какое имя и бюджет.
2. Найти hash предложения в журнале (поле `"hash"` записей этого action_id):
```
sudo -u metaexec grep 'p1#1' /srv/metaexec/metaexec/data/journal.jsonl
```
Взять значение поля `"hash"` из любой такой строки.
3. Закрыть (`done` - объект в порядке и доведён, `failed` - объект не нужен или сделан вручную):
```
sudo -u metaexec sh -c 'cd /srv/metaexec/metaexec && python3 -m metaexec --config config.json resolve "<id#n>" --as failed --reason "..." --hash <hash>'
```
Запускает ЧЕЛОВЕК. Агентам эта команда не даётся.

Что делает и чего не делает:
- `done` не делает объект нашим. Пауза такого объекта запрещена. Откатить действие через metaexec нельзя (`rollback` откажет). Всё правится в Ads Manager.
- Наш считается только объект, id которого пришёл в ответе Meta на наш запрос. Вывод команды пишет, принадлежит ли объект нам.
- Файл предложения после `resolve` не исполняется: нужен новый id предложения.
- Если объект остался в кабинете с меткой ` [mx ...]`, новое предложение с тем же именем откажет «имя занято». Такой объект разобрать вручную в Ads Manager.
- Повторно закрыть то же действие нельзя. Закрытие не отменяется: новая запись журнала не меняет старые.

## 8. Вариант установки под отдельным пользователем без sudo
- Код: `/opt/metaexec`. Все команды - из этой папки, из shell пользователя `<user>`, без sudo:
```
cd /opt/metaexec && python3 -m metaexec --config config.json --token-file /opt/metaexec/meta.token apply <полный путь к файлу предложения> --paperclip-key-file /opt/metaexec/paperclip.key
```
- Токен Meta: `/opt/metaexec/meta.token`, права 600.
- Ключ Paperclip: `/opt/metaexec/paperclip.key`, права 600. Это НЕ ключ Тимлида: отдельный ключ для чтения задач и комментариев.
- Обновление кода: сохранить свой `config.json`, скопировать код, вернуть `config.json`. `data/` (журнал `journal.jsonl` и `journal.head`) не трогать и не удалять.
- В `config.json` `approvers` = `["teamlead","owner"]`. Если его нет, добавить `"owner"`; без него не работает `--owner-ok`. Там же должны стоять `paperclip_company_id` и `paperclip_teamlead_id`.
- Журнал: если журнала ещё нет, `journal-init` (раздел 4) один раз. Если есть, не запускать.

## 9. Что остаётся (честно)
- Приёмка через Paperclip и `--owner-ok` защищает от ошибки и случайного запуска, но не от враждебного процесса с доступом к той же учётной записи. Для настоящей границы нужны отдельный пользователь и право комментариев Тимлида только у Тимлида.
- Защита от злого процесса сейчас: правила создания (эталоны, бюджет, рамки, чтение после создания) и запрет включения показа (раздел 1, список запретов и раздел 3).
- Настоящие ответы Meta и Paperclip на новые проверки (relaxation, чтение после создания, порядок комментариев, description) не проверены на живых данных; проверены тестами на заглушках.
- `rollback`, `resolve` и `journal-repair` приёмки не спрашивают: они работают по журналу и по своим правилам (разделы 6 и 7).
