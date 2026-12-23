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

Разовый клиент (`type: one_off`, срок доступа, свой токен): см. [RAZOVY-KLIENT.md](RAZOVY-KLIENT.md).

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

## 3a. Правки targeting и enhancements: руками (manual)

Пять типов описывают ручную правку таргетинга. Инструмент в Meta их не пишет: `apply` и `rollback` для таких действий отказывают с текстом «инструмент в Meta не пишет: используйте manual plan», `resolve` и `rollback` ничего не отправляют. Правку вносит человек в Ads Manager по инструкции из `manual plan`, инструмент только читает Meta (GET) и сверяет. Ключи у всех: `type`, `object`, `object_id`, `from`, `to`.

- `targeting_age` (object `adset`): сузить возраст. `from` и `to` - `{"age_min": N, "age_max": M}`, 13 <= min <= max <= 65; `to` внутри `from`, не равно ему.
  ```
  {"type": "targeting_age", "object": "adset", "object_id": "000000000000001", "from": {"age_min": 18, "age_max": 65}, "to": {"age_min": 25, "age_max": 45}}
  ```
  Не работает, если включён advantage audience (сначала `audience_expansion_off`) или задан `age_range`.
- `placements_exclude` (object `adset`): убрать площадки. `from` - список `publisher_platforms` из Meta или `null` (автоплейсмент, ключа нет). Допустимые: facebook, instagram, threads, messenger, audience_network, whatsapp (удаление whatsapp убирает и `whatsapp_positions`). `to` - непустой список без повторов; `threads` без `instagram` не допускается; только `audience_network` нельзя. При `from` = null whatsapp в `to` запрещён («whatsapp при автоплейсменте не добавляется: не подтверждено, что он входит в автоматические»), и запрещено, если в `to` все пять facebook, instagram, threads, messenger, audience_network.
  ```
  {"type": "placements_exclude", "object": "adset", "object_id": "000000000000001", "from": ["facebook", "instagram", "audience_network"], "to": ["facebook", "instagram"]}
  ```
- `audience_expansion_off` (object `adset`): выключить расширение аудитории. `from` - значения как сейчас (advantage_audience 1 или `null`, lookalike 1, custom_audience 1, targeting_optimization `"expansion_all"`), `to` - выключено (0, 0, 0, `"none"`). Включать нельзя. Lookalike не выключается при целях OFFSITE_CONVERSIONS, VALUE, APP_INSTALLS, APP_INSTALLS_AND_OFFSITE_CONVERSIONS: отказ.
  ```
  {"type": "audience_expansion_off", "object": "adset", "object_id": "000000000000001", "from": {"advantage_audience": 1, "lookalike": 1, "custom_audience": 1, "targeting_optimization": "expansion_all"}, "to": {"advantage_audience": 0, "lookalike": 0, "custom_audience": 0, "targeting_optimization": "none"}}
  ```
- `geo_exclude` (object `adset`): убрать страны и города из гео. `from` и `to` - `{"countries": [коды], "cities": [key]}`, `to` - подмножество `from`. Последнюю гео-цель убрать нельзя. Исключить город внутри включённой страны не поддерживается: сделать вручную в Ads Manager.
  ```
  {"type": "geo_exclude", "object": "adset", "object_id": "000000000000001", "from": {"countries": ["US", "CA"], "cities": []}, "to": {"countries": ["CA"], "cities": []}}
  ```
- `enhancements_off` (object `ad`): выключить улучшения креатива. `from` - список включённых сейчас (ключи `creative_features_spec` с OPT_IN и `contextual_multi_ads`, если OPT_IN), `to` - `[]`. Строки по объявлениям печатает preflight.
  ```
  {"type": "enhancements_off", "object": "ad", "object_id": "000000000000002", "from": ["<название улучшения>"], "to": []}
  ```

Правила `manual`:
- `manual plan <файл>` без `--record` только читает Meta и печатает инструкцию по-русски и по-украински. Журнал не меняется.
- `manual plan <файл> --record --hash <sha256 файла> (--owner-ok | --paperclip-key-file F)` сначала проверяет хэш и приёмку (без них отказ), потом свежим чтением сверяет `from` с живым значением и пишет `manual_plan`. Один незакрытый manual-план на объект. Больше одного targeting-действия на группу в предложении - отказ.
- Всё, что не из типов выше, в том же предложении - отказ: «остальные действия отдельным предложением».
- `manual check <action_id>` только читает Meta и сравнивает через `same()` (порядок списков, `1` и `"1"` не важны). Состояние по журналу этого action_id:
  - ЖДЁТ (нет записи): живое = до плана → «ещё не сделано», код 1, журнал не меняется.
  - СОВПАЛО: живое = план → пишется `manual_match`, «состояние совпало с планом», код 0.
  - РАЗБОР: живое ни то ни другое, или ответ неполный → `manual_review`, печать before / expected / сейчас, «целевая часть совпала: да/нет», остальные отличия, код 1.
  - ЗАКРЫТО: `manual check <id> --close --reason "..."` из ЖДЁТ или РАЗБОР → `manual_closed`, код 0.
  - ВОЗВРАЩЕНО: `manual check <id> --back` из СОВПАЛО или ЗАКРЫТО, когда живое = до плана → `manual_back`, «возврат подтверждён», код 0. Иначе печать отличий, записи нет, код 1.
- Тревога: если в Meta `advantage_audience` равен 1, а в плане не 1 - строка «ТРЕВОГА: ...». Такой возврат не подтверждается, пока живое не совпало с before.
- Откат таких правок тоже руками: вернуть в Ads Manager, потом `manual check <id> --back`.
- Enhancements: «совпало» только если у каждого ключа из плана (и `contextual_multi_ads`, если он там был) явный OPT_OUT и ни одного OPT_IN. Иначе РАЗБОР «данных нет - проверьте глазами».
- `resolve` закрывает старые незакрытые записи прежних версий (`resolved_*`), сети не трогает.
- Пункт 1 (from перед каждой записью): перед каждым intent и повтором после сверки объекты действия читаются заново, precheck повторяется; создающие действия сравнивают plan_hash элемента с планом. Расхождение: событие `stopped` для этого action_id, отказ «выполнено: ...; не выполнено: ...», дальше ничего не пишется.
- Пункт 2 (пространства id): `manual plan` (и превью) отказывает «id занят», если в журнале есть не-manual запись с proposal этого id или manual_* с другим хэшем; `apply` отказывает до приёмки и сети, если есть любые manual_* записи с proposal этого id. `rollback` и `resolve` manual_* записи не учитывают (targeting-действие без выполненного инструментом действия - по-прежнему «инструмент в Meta не пишет»).
- Пункт 3 (enhancements): в `before` пишутся `creative_id` и `adset_id`; нет id креатива - отказ при плане. Другая группа или другой креатив при check и `--back` = РАЗБОР (не «совпало», не возврат). Совпадение по креативу не ставится само, если id креатива поменялся: Ads Manager мог создать новый при выключении улучшений.
- Пункт 4 (имена в инструкции): рядом с ключами города, регионы, интересы (на любой глубине, в том числе flexible_spec), поведения и аудитории (custom_audiences, excluded_custom_audiences, exclusions) выводятся имена из живого targeting: «Имя (key 2420)» для городов и регионов, «Имя (id 123)» для интересов и аудиторий; без name - «имя не получено, сверить ключ ...» (uk: «ім'я не отримано, звірити ключ ...»). Блок «Сейчас в группе, не менять» - для правок targeting. Имена не придумываются.
- Пункт 5 (настройки группы): `manual plan` пишет в `before["settings"]` status, daily_budget, lifetime_budget, start_time, end_time, adset_schedule, optimization_goal (для объявления - у группы из плана). `check` и `--back`: при изменениях печатает «настройки совпали, но изменилось ещё: ...», отличия пишутся в note записи, код 1; при «ещё не сделано» тоже перечисляет. Старая запись без settings - «настройки на момент плана не записаны». Срок разового клиента проверяется после приёмки по часам клиента (`plan(clock=...)`), до чтения Meta.

Команды:
```
python3 -m metaexec --config config.json --token-file <token> manual plan <файл.json>
python3 -m metaexec --config config.json --token-file <token> manual plan <файл.json> --record --hash <sha256 файла> --owner-ok
python3 -m metaexec --config config.json --token-file <token> manual check p1#1
python3 -m metaexec --config config.json --token-file <token> manual check p1#1 --close --reason "..."
python3 -m metaexec --config config.json --token-file <token> manual check p1#1 --back
```

## 3b. Проверки после независимой проверки (П3-П8)
- П3, защищённые потомки: защищённое объявление защищает свою группу и кампанию от действий (apply и rollback). Защищённая группа защищает свою кампанию. Отказ: «... содержит защищённый объект, действие запрещено». Соседи не становятся защищёнными. Если не удалось прочитать потомков (ошибка чтения, нет `adset_id`/`campaign_id`) - отказ.
- П4, срок разового клиента: проверяется перед КАЖДОЙ записью в Meta (создание, пауза, переименование копии, откат), а не только в начале. Если срок `access_until` вышел между действиями, следующая запись не уходит.
- П6, откат (А: любого типа): dry-run печатает `план отката sha256: <X>` и что уйдёт в Meta. Live требует `--plan-hash <X>` и `--owner-ok` (вводится X в терминале). Без них отказ до POST. После приёмки откат перепроверяет объект: STOP, срок, защиту, новый снимок; план обязан совпасть с `--plan-hash`, иначе «объект изменился во время приёмки, повторите dry-run», POST нет. Дневной лимит откат не блокирует; откаты при этом считаются в лимите `apply`.
- П8, `token_file` разовых клиентов сравнивается по настоящему пути: симлинк на тот же файл = отказ конфига.

## 3c. Замена группы (replace): выключена по умолчанию

Вместо правки targeting в существующей группе (Meta на правку сбрасывает обучение) создаётся копия
с нужным targeting, проверяется и включается, а старая группа ставится на паузу. Действие -
`replace_adset` (ровно одно в предложении):
```
{"type": "replace_adset", "object": "adset", "object_id": "<цифры>",
 "fix": {"type": "targeting_age", "from": {...}, "to": {...}}}
```
`fix.type` - одно из исправлений targeting (`targeting_age`, `placements_exclude`,
`audience_expansion_off`, `geo_exclude`).

Включение в config.json (ключи необязательные, по умолчанию выключено):
- `"allow_replace": true` - без него замена отказывает до сети;
- `"auto_clients": ["<ключ клиента>"]` - только перечисленные клиенты.

Запуск: `replace <proposal.json>` - без `--live` только чтение и план, журнал не меняется.
С `--live --hash <sha256> --paperclip-key-file K` (или `--owner-ok`) пишет в Meta. Повтор той же
команды продолжает замену по журналу. Коды: 0 - готово, 1 - РАЗБОР или откат, 2 - ТРЕВОГА
(смотреть журнал, replace_alarm), 3 - отказ до записи.

Ограничения: одна замена на группу за 7 дней; группа ACTIVE, бюджет в одном месте (группа или
CBO), без lifetime_budget, 1-3 объявления. Откат замены командой `rollback` не делается.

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
Код 1 - есть изменения вне журнала. Окна сверки короткие и у каждой записи журнала (intent, created, done, откат): от `ts` минус 60 с до `ts` плюс 5 мин (intent без done/created - плюс 10 мин). Поздний done не открывает окно на сутки. Строки с `target` в типе события (правки targeting) печатаются всегда с пометкой «сверить человеку»; enhancements и правки targeting окон не дают.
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
- Откат, живой (требует созданный журнал, как и живой `apply`). Сначала dry-run, из его вывода взять `план отката sha256: <X>`. Живой откат любого типа (имя, бюджет, создание, копия, targeting) требует `--plan-hash <X>` и `--owner-ok` (владелец вводит X в терминале). Без них отказ до запроса к Meta:
```
sudo -u metaexec sh -c 'cd /srv/metaexec/metaexec && python3 -m metaexec --config config.json --token-file /srv/metaexec/meta.token rollback p1#1 --live --plan-hash <X из dry-run> --owner-ok'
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
7. Откат: `rollback p1#1` (dry-run, взять `план отката sha256: <X>`), потом `rollback p1#1 --live --plan-hash <X> --owner-ok` (команды из раздела 4). Проверить в Ads Manager.
8. ОБЯЗАТЕЛЬНО вернуть `"live": false` отдельным шагом. Это делается и тогда, когда проба или откат не удались; сначала вернуть, потом разбирать.

## 6. Откат и сбои
- `rollback <action_id>` откатывает одно выполненное действие: имя, бюджет. Пауза не откатывается никогда: включать вручную в Ads Manager.
- Если после нашей записи Meta сама поменяла `updated_time` объекта, rollback откажет «объект изменён». Тогда откатывать вручную в Ads Manager.
- Созданные объекты не удаляются: они ставятся на паузу и получают в имя пометку ` [отменено]`. Метка создания (` [mx ...]`) при откате остаётся в имени.
- Откат в live дневной лимит не проверяет: лимит исчерпан - откат всё равно проходит. Откаты видны лимиту `apply` (считаются там). 3-дневное окно бюджета на откат не действует.
- Откат любого действия в live: `--plan-hash <X>` (sha256 из dry-run) и `--owner-ok`. Dry-run печатает план: что уйдёт в Meta. Если Meta после записи добавила элемент в список targeting (например, `publisher_platforms += "messenger"`), действие `unknown`; dry-run и live отката печатают эту лишнюю строку. Такой откат возвращает targeting целиком к `before`, если живой targeting совпадает с отправленным плюс только эти добавления. Если значение изменилось, или живой targeting уже как до действия, откат отказывает.
- Создание группы и копия в кампанию с защищённым объявлением разрешены (новая группа на паузе). Если кампания имеет общий бюджет, выводится ВНИМАНИЕ, и precheck отказывает (CBO).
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

Команда `resolve` закрывает застрявшее действие вручную: пишет в журнал `resolved_done` или `resolved_failed`. Сети нет, токен не читается. Исключение - правки targeting (`targeting_age`, `placements_exclude`, `audience_expansion_off`, `geo_exclude`): для них `--as done` читает живой targeting (только чтение, POST не делается) и пишет обычное `done`, если он совпал с отправленным; нужен `--token-file` (у разового клиента - его `token_file` из config, пока срок не вышел). Без токена `--as done` отказывает. Если живой targeting уже совпал с отправленным, `--as failed` отказывает: правка применена. Закрытое так действие откатывается командой `rollback`. Применять только в трёх случаях:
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

## 8a. Очередь заявок (queue)
Агенты (пользователь `agents`) не видят токен и программу. Они кладут заявку в папку, `queue --once` (пользователь `metaexec`) забирает её, делает `manual plan` или `manual check` и пишет `<id>.md` и `<id>.json` в папку ответов. Только GET, кроме записи `manual_plan` в журнал. Правила для агентов: `docs/PRAVKI-AGENTAM.md`.
- Блок в `config.json` (необязательный; без него `queue` отказывает, старые config работают как раньше):
```
"queue": {"requests_dir": "/srv/metaexec/queue/requests", "results_dir": "/srv/metaexec/queue/results", "max_per_run": 5, "max_graph_requests": 200}
```
Пути относительные - от папки config. Ключи ровно эти. Три папки (requests, results, data_dir) существуют, различны и не вложены друг в друга. Сам папки не создаёт.
- Права без root, через POSIX ACL (проверить вживую: есть ли `setfacl` на этой машине, `which setfacl`):
  - Все три уровня (`queue`, `queue/requests`, `queue/results`) создаёт и владеет ими `metaexec`, режим 700. Порядок важен: сначала mkdir и chmod, ACL последним. Команды из shell пользователя `metaexec`, без sudo:
```
mkdir -p /srv/metaexec/queue/requests /srv/metaexec/queue/results
chmod 700 /srv/metaexec/queue /srv/metaexec/queue/requests /srv/metaexec/queue/results
setfacl -m u:agents:x /srv/metaexec /srv/metaexec/queue
setfacl -m u:agents:rwx /srv/metaexec/queue/requests
setfacl -d -m u:metaexec:r /srv/metaexec/queue/requests
setfacl -m u:agents:rx /srv/metaexec/queue/results
setfacl -d -m u:agents:r /srv/metaexec/queue/results
getfacl /srv/metaexec/queue/requests /srv/metaexec/queue/results
```
  - Не делать `chmod` на папки после `setfacl`: chmod на группу меняет маску ACL и гасит права `agents`.
  - Файл заявки `agents` создаёт с правами 0644 (umask 022). Файл с 0600 (например, от `mktemp`) metaexec не прочитает из-за маски ACL: придёт отказ «не открыт». Исправление: `chmod 644 <файл>`, следующий запуск его возьмёт.
  - Проверить вживую: что `setfacl` есть на машине (`which setfacl`), что agents пишет заявку, metaexec её читает и пишет ответ, а agents его видит.
  - `config.json`, токен, `data/` закрыты для `agents`: владелец `metaexec`, права 600/700.
- `data_dir` и журнал принадлежат тому же пользователю, что запускает `queue` (`metaexec`). Файлы журнала 0600: два разных пользователя одним журналом не пользуются.
- Запуск по таймеру (crontab пользователя `metaexec`), полными путями, с ограничением времени:
```
*/10 * * * * cd /srv/metaexec/metaexec && timeout 540 /usr/bin/python3 -m metaexec --config /srv/metaexec/metaexec/config.json --token-file /srv/metaexec/meta.token queue --once >> /srv/metaexec/queue.log 2>&1
```
Занятый замок (`data/queue.lock`) - запуск выходит с сообщением, код 0.
- Что видно в stdout: только `<id>: <статус>`. Содержимое заявок и ответов Meta в stdout не печатается.
- Повторы: заявка с тем же id и тем же содержимым обрабатывается один раз (`data/queue.seen`). Тот же id с другим содержимым - отказ в файл `<id>-povtor-<sha8>.md`, старый результат не перезаписывается. Заявка, остановленная на середине («started» без «done»), получает «прервано, проверьте вручную» и больше не выполняется.
- Лимиты Meta (коды 4, 17, 32, 613, 80004) и бюджет `max_graph_requests` останавливают запуск; заявка не помечается готовой и берётся в следующем запуске.
- Выключить: убрать строку из crontab (тогда запусков нет) или убрать блок `queue` из config (тогда команда отказывает). Журнал и `queue.seen` при этом не трогать.
- Заявка `cancel` (отмена плана из очереди): пишет только `manual_closed` в журнал, Meta и токен не трогает. Можно, только если все записи плана от очереди (`accepted_by="queue"`) и клиент совпадает, и каждое действие в ЖДЁТ или уже ЗАКРЫТО. Иначе отказ целиком, ничего не пишется. STOP-файл отмене не мешает.
- Протухание: при каждом запуске план из очереди в ЖДЁТ старше 7 дней (от `ts` записи manual_plan, не меньше 7×24 ч) закрывается `manual_closed` с причиной «план из очереди протух». В stdout `<action_id>: ЗАКРЫТО`. Планы людей не трогаются.
- Ошибка записи ответа в `results` (OSError, диск, права): готовые `<имя>.md` и `<имя>.json` атомарно кладутся в `data/queue.pending/`, заявка в `queue.seen` получает состояние `unsent`. Запуск останавливается, следующие заявки не начинаются, код выхода `2`, в stdout строка с именем ответа. Следующий запуск первым делом дописывает pending в `results` (без повторной обработки и без запросов к Meta), помечает заявку готовой и удаляет pending. Если не вышло, снова код `2`.
- Закрыть зависший план (человек, из-под `metaexec`, без очереди): `manual check <action_id> --close --reason "причина"`. Запись `manual_closed` в журнале; агентам отдаётся статус ЗАКРЫТО.
- Запись `accepted_by="queue"` в журнале - НЕ приёмка. `apply` и `rollback` того же id и action_id после неё отказывают. Инструкцию человеку - только после приёмки Тимлида в Paperclip.

## 8b. Авто-очередь замен (auto-queue): выключена по умолчанию

Агент кладёт заявку замены в папку, `auto-queue --once` забирает её и выполняет `replace` только после приёмки в Paperclip. Выключена по умолчанию. Включают только владелец: ключи `allow_replace` и `auto_clients` в `config.json`, блок `auto_queue`. Без блока или без `allow_replace: true` команда отказывает до токена и сети.

- Блок в `config.json` (необязательный, ключи ровно эти; пути относительные - от папки config):
```
"auto_queue": {"requests_dir": "/srv/metaexec/auto/requests", "results_dir": "/srv/metaexec/auto/results", "max_per_run": 1}
```
Папки `requests_dir`, `results_dir` и `data_dir` существуют, различны и не вложены друг в друга и в папки блока `queue`.
- Права папок - как в разделе 8a: `metaexec` владеет, режим 700, ACL на запись для `agents` в `requests` и на чтение в `results`. Сам папки не создаёт.
- Заявка: `<id>.json` = `{"id": "<id>", "kind": "replace", "proposal": {...}}`. `id` = имя файла без `.json`; `proposal.id` тот же. Одно действие `replace_adset`, как в разделе 3c. Срок заявки - 50 ч от первого запуска, который её увидел (T0 в учёте `data/auto.queue.jsonl`); время файла не берём. Если учёт пропадает, срок начинается сначала (см. `docs/OGRANICHENIYA.md`, раздел 1).
- Приёмка только Paperclip: в задаче строка `принято sha256:<хэш>`, где хэш = sha256 предложения (`P._hash`). Нет приёмки или Paperclip недоступен - ничего не пишется ни в Meta, ни в журнал; результат «ЖДЁТ ПРИЁМКИ» с нужной строкой, заявка пробуется в следующем запуске и не расходует `max_per_run`.
- Каждый запуск сначала продолжает все незавершённые замены из журнала (`replace_start` без `replace_done`, `replace_rolled_back`, `replace_review`), даже если файла заявки уже нет. Потом новые заявки по одной, не больше `max_per_run`.
- Результаты: `<id>.md` и `<id>.json` в `results_dir`. Повтор того же файла (тот же sha) не берётся. Закрытый номер (исход есть) снова не выполняется: на новую подачу (файл пропал и появился или изменилось время изменения) - один ответ «подайте с новым номером», замены нет. Временный отказ (Meta обрабатывает, лимит, сеть после `replace_start`) не помечается готовым.
- Токен: разовый клиент - его `token_file` и `access_until`; иначе `--token-file`.
- В stdout только `<id>: <статус>`. Тревога - строка `ТРЕВОГА` и код выхода 2.
- Запуск по таймеру (crontab пользователя `metaexec`), полными путями:
```
0-59/10 * * * * cd /srv/metaexec/metaexec && timeout 540 /usr/bin/python3 -m metaexec --config /srv/metaexec/metaexec/config.json --token-file /srv/metaexec/meta.token --paperclip-key-file /srv/metaexec/paperclip.key auto-queue --once >> /srv/metaexec/auto.log 2>&1
```
`max_per_run` = 1 в этом примере. Минуты разведены: auto-queue на `0-59/10`, guard на `5-59/10`, чтобы не сталкиваться на замке. Занятый замок (`data/auto.lock`) - выход с сообщением, код 0.
- Ключ верхнего уровня `"test_accounts"` (необязательный, список `act_N`, по умолчанию пусто) нужен только пробе замены (`metaexec.probe --config`): проба работает только с кабинетами из этого списка. Вписывает владелец.
- Повтор уже начатой замены (`replace_start` есть) приёмку не спрашивает: берёт её из журнала. Повтор ничего не включает и не копирует; итог - РАЗБОР (или пауза своей новой, если обе ACTIVE в первый час от старта).
- Перед включением новой инструмент читает старую группу и её объявления заново: группа PAUSED, как в снимке, бюджет тоже. Иначе РАЗБОР, новая не включается.
- Отложенные сверки. После `replace_done` в 5 минут, 1 час и 24 часа читаются новая и старая группы и объявления новой. Метка действует до 30 минут (5m), 3 часов (1h) и 36 часов (24h) от `replace_done`; берётся последняя наступившая метка. Сверка только читает, кроме одного случая: старая и новая обе ACTIVE, метка не просрочена, нет STOP, нет защищённых (и их родителей), клиент не `watch_only`, `live` true - тогда пауза только своей новой. Любое другое расхождение (бюджет, targeting, объявление добавлено человеком, новая отключена/включена не так, `DISAPPROVED`/`WITH_ISSUES` у группы или объявления) - только тревога, ничего не выключается. Просроченная метка - только чтение и тревога, даже если всё сошлось. Каждая метка пишется один раз (`replace_recheck`); одна сверка закрывает все наступившие метки. Результат - `results_dir/<id>-sverka-<метка>.md`.
- Окна наблюдения и отказы. Тревога без Meta: Meta не читается больше 2 часов от первого сбоя (60 минут, если замена в работе или начата за последние 6 часов), либо больше 2 часов без удачного чтения после метки сверки (после `replace_pause_old_intent` для наблюдения); счёт идёт по времени, а не по числу неудачных чтений. Такая тревога открывается и без токена и сети.
- Сторож замен (`replace_guard_running`, `replace_guard_fail`, `replace_guard_review`; тревоги `guard_none`, `guard_unread`, `guard_review`, `guard_rejected`). Каждый запуск (после сверок, и после каждой новой заявки, по которой появилась замена) читает Meta только на чтение (GET). Берутся пары журнала: с `replace_done` или `replace_rolled_back` за последние 7 суток; с РАЗБОРОМ или без итога - без срока давности; и с незавершённой серией сбоев или ожидания, или с открытой `guard_unread`, и только те, где старая группа крутилась до замены. Читается: кабинет (`account_status`), группа (`status`, `effective_status`, `end_time`, `lifetime_budget`, `budget_remaining`), кампания (`status`, `effective_status`, `stop_time`, `lifetime_budget`, `budget_remaining`), объявления. Состояние пары: `rejected` (у новой группы ACTIVE объявление или группа DISAPPROVED / WITH_ISSUES) - тревога `guard_rejected` сразу; `running` - крутится, отметка при нужде; `review` (группа или объявление на модерации: IN_PROCESS, PENDING_REVIEW, PREAPPROVED) - тревоги нет, пока не прошло 30 минут от паузы старой (если замена не закончена) или от первой записи ожидания, потом `guard_review`; `none` (ни одна группа не крутится) - `guard_none` сразу; `unread` (сбой чтения) - запись `replace_guard_fail`, одна на запуск; тревога `guard_unread` через 2 часа от первой записи серии (60 минут, если замена за последние 6 часов или незавершённая). Пока есть серия сбоев или ожидания у пары, новые замены её кабинета не начинаются: заявка ждёт (`ОТЛОЖЕНО`). Самозакрытие: открытая `guard_unread`, чтение вернулось и группы крутятся - тревога закрывается сама (`replace_alert_close` с `auto`), файл убирается. Другие виды сами не закрываются. Не крутится по признакам: `account_status` 2, 3, 7, 8, 100, 101 (кабинет отключён или долг); срок группы (`end_time`) или кампании (`stop_time`) в прошлом; `lifetime_budget` > 0 и `budget_remaining` = 0. Meta не отдаёт явного признака исчерпания дневного бюджета: по дневному бюджету сторож не судит, это не гадается. Если `account_status` не пришёл в ответе, в причине пишется «account_status Meta не отдала», пара не объявляется выключенной. Сторож идёт и при `allow_replace` = false, без ключа Paperclip. Тревога по `guard_none` молчит после `alert-close --confirm-none-running`, пока не увидит, что группа крутится. Инструмент никуда не шлёт: файлы и код надо читать.
- Команда `guard --once` (ручная или отдельный cron): тот же сторож, только GET, без записей в Meta. Свой замок `data/guard.lock`, `auto.lock` не берёт, блок `auto_queue` и `allow_replace` не нужны. Файлы тревог - в `results_dir` (без блока - в `data_dir`). Коды: 0 - штатно; 2 - тревога (печать `ВЛАДЕЛЬЦУ: <id>`); 3 - отказ конфигурации; 4 - ожидание (замок занят или сбой чтения ждёт следующего запуска). Строка cron:
```
5-59/10 * * * * cd /srv/metaexec/metaexec && timeout 540 /usr/bin/python3 -m metaexec --config /srv/metaexec/metaexec/config.json --token-file /srv/metaexec/meta.token guard --once >> /srv/metaexec/guard.log 2>&1
```
- Доставка тревог (`alert_delivery`): необязательный ключ верхнего уровня, по умолчанию выключено; без ключа ничего не шлётся. Пример (выключено по умолчанию, это не включено):
```
"alert_delivery": {"command": ["/srv/metaexec/bin/tell-owner"], "timeout_sec": 30, "budget_sec": 120}
```
`command` - argv без shell, текст тревоги приходит в stdin (utf-8); код 0 - доставлено. Всё, что уходит в команду, проходит очистку: содержимое файлов токенов и ключа, `EAA…`, `token=…`, `Bearer …`, длинные строки из `[A-Za-z0-9_-]` вырезаются. Таймаут убивает команду, остальные тревоги в этом запуске не шлются. Состояние - `data/delivery.json`, замок `data/delivery.lock` (занят - пропуск). Не доставленная тревога уходит в следующий запуск; открытая тревога с той же причиной напоминает раз в сутки текстом «напоминание: …». Когда владелец проверил, что тревоги нет, или ушло «Восстановилось», или тревога закрыта `alert-close`, память об отправке удаляется: проблема, вернувшаяся после этого, - новая тревога. Пол 1 час между сообщениями по одной тревоге (против мигания; «Восстановилось» считается; придержанное уходит на первом запуске после часа, если проблема ещё открыта). Тревоги «обе группы включены» и «ни одна группа не включена» пола не имеют. Смена причины уходит сразу. Владелец тревоги - роль, которая её открыла (`owners`); отметку gone ставит только владелец (он проверил, что тревога не нужна). Запись тревоги, которую владелец не подтвердил пропавшей, не стирается по времени; удаляется после 30 дней без появления. Запасная папка состояния - `alert_delivery.fallback_state_dir`, иначе `/dev/shm/metaexec-<пользователь>`; если нет и её, сообщения уходят только в 09 и 21 UTC. Диск: ENOSPC/EDQUOT - «нет записи на диск»; прочий errno - «не могу записать файл, скажите разработчику агентства». Сбой журнала или диска: команда получает строку «сбой» напрямую, без записи состояния. Если диск полон, состояние не пишется, и возможны повторы каждый запуск.

Команда ОБЯЗАНА возвращать ненулевой код при ошибке, иначе тревога считается доставленной. Пример на curl: `curl --fail -s -X POST --data-binary @- https://<шлюз-владельца>/alert` (`--fail`: HTTP 4xx/5xx - код не 0). `budget_sec` (целое > 0, по умолчанию 120) - общий бюджет времени на один запуск: каждая тревога - своя попытка с таймаутом min(`timeout_sec`, остаток бюджета); после таймаута следующие тревоги не прерываются; когда бюджет кончился, остальные не пробуются и остаются недоставленными до следующего запуска. Порядок: сначала тревоги, которые раньше не падали (по важности, от высокой), потом падавшие (по времени первого сбоя). Отпечаток: тревога замены - ключ `alert|<action_id>|<причина>` (не вид и не время). Тот же отпечаток (вид, группы, причина без дат и цифр как `#`) не шлётся повторно; новый текст или выше важность - шлётся; тот же новый отпечаток - не раньше часа после последней отправки; доставленная тревога напоминает раз в сутки (строка «напоминание: »). Важность: 3 - обе группы ACTIVE; 2 - ничего не крутится, отказ, сверка, зависший auto.lock; 1 - сбои, ожидание, отложенная заявка, лимит расходов; 0 - срок сверки, бюджет человека.
`alert-test` - пробное сообщение (в тексте «проверка») настоящим путём: scrub, команда, таймаут. Состояние не пишет. Код 0 - команда вернула 0; код 1 - команда вернула не 0 или `alert_delivery` не настроен. Запускать после настройки команды: `metaexec --config config.json alert-test`.
- Пульс сторожа: после удачного `guard --once` пишется `data/guard.ok` (время). Пульс не пишется при ошибке сторожа, при паре `unread`, при занятом журнале, при изменившейся паре, при сбое диска или журнала. Пульс авто-очереди `data/auto.ok` пишется, когда проход `auto-queue` дошёл до конца без исключения и Meta читается (кабинет отвечает на GET). Без Meta и при сбое пульс не обновляется.
- `guard-status [--max-age N]` - только чтение: без токена, без сети, файлов не создаёт. Проверяет пульс `guard.ok` всегда и `auto.ok`, если в config есть `auto_queue`. Порог возраста - из config `"pulse_max_age_min": {"guard": 30, "auto_queue": 30}` (по умолчанию 30 минут каждый); `--max-age` задан явно - перекрывает оба. Пульс из будущего дальше 5 минут - код 1, строка содержит «из будущего». Печатает возраст пульсов, число открытых тревог и недоставленных (при выключенной доставке все открытые считаются недоставленными). Код 0 - только если пульсы в порядке, журнал читается и недоставленных нет; иначе код 1.
- Битый или нечитаемый журнал: `alerts` не падает, печатает строку и даёт код 2; `alerts --json` - список из одного элемента `{"id":"journal","kind":"journal_broken","reason":...}`.
- Зависший `auto.lock`: `auto-queue` пишет `data/auto.lock.info` (pid и время старта) и удаляет его при выходе. `guard --once`: если процесс из `auto.lock.info` жив дольше 30 минут - файл `OWNER-ALERT-auto-lock.md` в `results_dir`, печать `ВЛАДЕЛЬЦУ: auto-lock`, код 2; `alerts --json` показывает его как `kind` = `auto_lock`. Сам сторож процесс не останавливает: проверить pid руками.
- Тревоги (`replace_alert_open`). Файл `OWNER-ALERT-<id>.md` в `results_dir`, строка stdout `ВЛАДЕЛЬЦУ: <id>`. Пока тревога открыта, каждый запуск `auto-queue` возвращает код 2; сверки, сторож, доведение незавершённых замен и откат работают. Пока открыта тревога по любой замене кабинета, новые замены этого кабинета не начинаются: заявка ждёт (`ОТЛОЖЕНО`). Закрывает человек после проверки в Ads Manager: `metaexec --config config.json alert-close <id>#1 --reason "что проверено"` (`replace_alert_close`). Перед закрытием команда читает живое состояние пары. Если группы не крутятся или не прочитаны, закрытие отказывает; тогда после проверки добавьте `--confirm-none-running`. `--token-file` - как у остальных команд (разовый клиент берёт свой `token_file`). Без токена чтение не удаётся, и закрытие с `--confirm-none-running` тоже нужно. Список открытых: `metaexec --config config.json alerts --json` (только чтение журнала). Поле `new` - тревога открыта или обновлена в этом запуске или позже (по `data_dir/auto.run`); `updated` - время последнего обновления вида тревоги (если было). Наблюдение: если ни одна группа не ACTIVE 30 минут после паузы старой или обе ACTIVE - тревога; обе ACTIVE в первый час от старта сначала ставят на паузу свою новую. Сам инструмент никуда не шлёт, кроме команды `alert_delivery` (если она задана, ниже): файл и код 2 надо читать. Причины независимы: у одной замены может быть несколько открытых тревог (`guard_*`, `sverka`, `human_budget`, `srok`, `meta`, `watch`, `alarm`); каждая закрывается отдельно. `guard_unread`, `guard_review` и `guard_settle` закрываются сами, когда чтение вернулось и группа крутится (вид тот же). Тревога `guard_settle`: Meta не обновила объявления после паузы старой дольше срока; открытая `guard_review` при таком состоянии обновляется до `guard_settle`. Тревоги `none_active` (наблюдение владельца) нет, если после паузы старой guard-тревога уже открывалась (открытая или закрытая человеком). `human_budget` - бюджет поменял человек: самая новая активность бюджета группы или кампании после `replace_done`, текст называет actor. Если человек выключил группу, это тоже названо в тексте причины (активности `update_ad_set_run_status`, `update_campaign_run_status`). `human_budget` и `srok` (сверка просрочена) не блокируют новые замены кабинета (`NONBLOCKING_KINDS`). Группа ACTIVE со `start_time` в будущем - состояние `none` с пояснением.
Лимит расходов (`spend_cap`, `amount_spent`) при `spend_units_confirmed` = false (по умолчанию): превышение не меняет состояние пары, а открывает тревогу журнала `spend_cap` с сырыми числами в причине (`amount_spent X, spend_cap Y, валюта Z`). Сторож сам закрывает её, когда чтение удалось и превышения нет. Человек закрыл тревогу через `alert-close` без причины cause - такую же тревогу не открываем 24 часа. Множитель минорных единиц - в `metaexec/money.py` (валюты без копеек - 1, остальные - 100), не подтверждён живым GET. `spend_units_confirmed` = true включает прежнее поведение: NONE и `guard_none`. Перед true запустите на тестовом кабинете: `metaexec --config config.json --token-file <файл> spend-units --account act_<id>` (только GET; печатает сырые `amount_spent`, `spend_cap`, валюту и вывод о единицах; конфиг не меняет). `amount_spent` обнуляется при сбросе лимита.
- Отметка `data_dir/auto.alive` пишется каждым запуском `auto-queue` после сверок и до новых заявок, только если Meta читается: хотя бы один клиент из `auto_clients` (есть в `clients`, не просрочен) отвечает на чтение своего кабинета. Иначе отметка не обновляется, печать «авто-очередь: Meta не читается (токен), отметка auto.alive не обновлена». Счётчик `data/auto.nometa`: тревога через 2 часа от первого неудачного чтения (60 минут, если замена за последние 6 часов или незавершённая); при успешном чтении счётчик удаляется. Новая замена с `live` стартует только при блоке `auto_queue` и отметке не старше 30 минут; повтор незавершённой замены и проба такой проверки не требуют.
- Мёртвый токен и сбой Meta до `replace_start`: заявка ждёт, статус `ОТЛОЖЕНО`, срок 50 часов от T0 (`docs/OGRANICHENIYA.md`, раздел 2). Ошибка токена или прав (коды Meta 1, 2, 4, 10, 17, 32, 102, 190, 613, 80004, 200-299) и сеть называются в тексте сообщения: «токен или права» / «сеть или сбой Meta».
Последняя причина ожидания заявки - `data/auto.deferred.json` (`{id: {sha, reason, at}}`), только для текста сообщения. Отдельных тревог `paperclip`, `no_accept`, `deferred`, `denied` и `auto.notices.json` нет: исход заявки - одно сообщение (`docs/OGRANICHENIYA.md`, разделы 1-3).
- Чтение Meta идёт вне замка журнала. Занятый замок журнала не сжигает заявку: она ждёт следующего запуска.
- Одна застрявшая заявка не задерживает остальные: ОТЛОЖЕНО без `replace_start` (открытый manual-план, лимит, `--token-file`, тревога, токен) не занимает `max_per_run`.
- Выключить: убрать строку из crontab или блок `auto_queue` из config, либо `allow_replace` = false. Журнал и `auto.seen` не трогать. Отложенные сверки и тревога при этом продолжают работать, пока есть ожидающие записи в журнале.

## 9. Что остаётся (честно)
- Приёмка через Paperclip и `--owner-ok` защищает от ошибки и случайного запуска, но не от враждебного процесса с доступом к той же учётной записи. Для настоящей границы нужны отдельный пользователь и право комментариев Тимлида только у Тимлида.
- Защита от злого процесса сейчас: правила создания (эталоны, бюджет, рамки, чтение после создания) и запрет включения показа (раздел 1, список запретов и раздел 3).
- Настоящие ответы Meta и Paperclip на новые проверки (relaxation, чтение после создания, порядок комментариев, description) не проверены на живых данных; проверены тестами на заглушках.
- `rollback`, `resolve` и `journal-repair` приёмки не спрашивают: они работают по журналу и по своим правилам (разделы 6 и 7).
