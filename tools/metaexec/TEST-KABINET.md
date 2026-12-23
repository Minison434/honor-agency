# Проверка вживую на пустом тестовом кабинете

Сценарий для человека. Ничего отсюда не запускать автоматически: это ручная проверка на живом Meta API, и она пишет в кабинет. Все команды ниже - образцы, id и пути заменить на свои. В отчёты и в чат токен и настоящие id не вставлять.

## Что нужно

- Свой тестовый рекламный кабинет `act_<ACT_ID>` без клиентов и без рабочих кампаний. Денег не тратится: всё создаётся в PAUSED и без объявлений.
- Токен в файле `<TOKEN_FILE>` с правами 600 (`chmod 600 <TOKEN_FILE>`). Токен не печатать (`cat` только внутри `$(...)` в заголовке), не класть в логи и не вставлять в отчёты.
- Отдельная папка данных `<TEST_DATA_DIR>` под журнал, отдельный `test-config.json`. Боевой журнал и боевой config не трогать.
- Тест-клиент `test-kabinet` в config (см. шаг 4).

Заглушки: `<ACT_ID>` - номер кабинета без `act_`, `<CAMPAIGN_ID>`, `<ADSET_ID>`, `<ADSET2_ID>` - id из ответов Meta, `<X>` - sha256 из вывода dry-run.

## Шаг 1. Кампания в PAUSED

```
curl -s -X POST "https://graph.facebook.com/v23.0/act_<ACT_ID>/campaigns" \
  -H "Authorization: Bearer $(cat <TOKEN_FILE>)" \
  --form-string "name=TEST-KABINET metaexec" \
  --form-string "objective=OUTCOME_TRAFFIC" \
  --form-string "status=PAUSED" \
  --form-string "special_ad_categories=[]" \
  --form-string "is_adset_budget_sharing_enabled=false"
```

Сохранить ответ как `step1-campaign.json`. Из него взять `id` → `<CAMPAIGN_ID>`.

Если Meta требует другие поля или отказывает - записать текст ошибки и остановиться.

## Шаг 2. Группа в PAUSED без объявлений

Группа `G1` (для правок возраста, площадок, гео). `advantage_audience` = 0, иначе `targeting_age` откажет.

```
curl -s -X POST "https://graph.facebook.com/v23.0/act_<ACT_ID>/adsets" \
  -H "Authorization: Bearer $(cat <TOKEN_FILE>)" \
  --form-string "name=TEST-KABINET G1" \
  --form-string "campaign_id=<CAMPAIGN_ID>" \
  --form-string "status=PAUSED" \
  --form-string "daily_budget=<MIN_BUDGET>" \
  --form-string "billing_event=IMPRESSIONS" \
  --form-string "optimization_goal=LINK_CLICKS" \
  --form-string "destination_type=WEBSITE" \
  --form-string "bid_strategy=LOWEST_COST_WITHOUT_CAP" \
  --form-string 'targeting={"geo_locations":{"countries":["US","CA"]},"age_min":18,"age_max":65,"publisher_platforms":["facebook","instagram","audience_network"],"targeting_automation":{"advantage_audience":0}}'
```

- `<MIN_BUDGET>` - минимальный дневной бюджет валюты кабинета (в минимальных единицах, например центы). Уточнить в Ads Manager.
- Сохранить ответ как `step2-adset-g1.json`. `id` → `<ADSET_ID>`.

Группа `G2` для шага 6 (расширение аудитории). Та же команда, имя `TEST-KABINET G2`, но `targeting_automation` = `{"advantage_audience":1}` (без возрастного сужения). `id` → `<ADSET2_ID>`.

Если Meta не даёт создать группу без объявлений или требует других полей - записать текст ошибки и остановиться. Объявления не добавлять.

## Шаг 3. Config и журнал

`test-config.json`: как в INSTALL.md (раздел 2), с такими отличиями:
- `data_dir` - `<TEST_DATA_DIR>`;
- клиент `test-kabinet`: `account` = `act_<ACT_ID>`, `mode` = `full`, `protected` = `[]`;
- `approvers` содержит `"owner"`;
- `live` = `true` только на время проверки, потом вернуть `false`.

Журнал:
```
python3 -m metaexec --config test-config.json journal-init
```

## Шаг 4. Ручная правка targeting (manual): порядок для каждой правки

`apply` и `rollback` targeting не пишут: для такого действия они отказывают с текстом «инструмент в Meta не пишет: используйте manual plan». Правку вносит человек в Ads Manager тестового кабинета по инструкции из `manual plan`.

Для каждой правки (`targeting_age`, `placements_exclude`, `geo_exclude` на `G1`; `audience_expansion_off` на `G2`):

1. GET до: `curl -s "https://graph.facebook.com/v23.0/<ADSET_ID>?fields=id,name,status,updated_time,targeting,optimization_goal,daily_budget" -H "Authorization: Bearer $(cat <TOKEN_FILE>)"` → `<шаг>-before.json`.
2. Файл предложения `<шаг>.json` (формат - INSTALL.md, раздел 3). Action, например:
   `{"type":"targeting_age","object":"adset","object_id":"<ADSET_ID>","from":{"age_min":18,"age_max":65},"to":{"age_min":25,"age_max":45}}`
3. План, без записи в журнал: `python3 -m metaexec --config test-config.json --token-file <TOKEN_FILE> manual plan <шаг>.json`. Печатаются инструкции по-русски и по-украински. Сохранить вывод.
4. Человек вносит правку в Ads Manager тестового кабинета: только то, что в инструкции. Больше ничего не менять.
5. Сверка: `python3 -m metaexec --config test-config.json --token-file <TOKEN_FILE> manual check <pid>#1`. Ожидаем «состояние совпало с планом» (код 0). Если «ещё не сделано» или РАЗБОР - записать вывод целиком.
6. GET после → `<шаг>-after.json`.
7. Записать, что дописал Ads Manager: ключи, которых не было в before (например `age_range`, `targeting_automation`), порядок списков, как GET показывает `advantage_audience` при 0 и при отсутствии ключа (0/null).
8. Возврат, вручную: вернуть `<шаг>-before.json` в Ads Manager. Потом `manual check <pid>#1 --back` → «возврат подтверждён» (код 0). Если отличия - записать их, запись в журнал не делается.
9. GET после возврата → `<шаг>-rollback.json`. Сравнить с `<шаг>-before.json` по `targeting`.

Проверка отказа: `apply <шаг>.json` и `rollback <pid>#1` на этом действии должны дать отказ «инструмент в Meta не пишет» и не делать запросов записи (зафиксировать текст).

`<pid>` - `id` из файла предложения, `#1` - номер действия.

## Шаг 5. Дополнительные проверки (без записей)

- Группа `G3`: та же curl-команда, имя `TEST-KABINET G3`, но в `targeting` вообще нет `targeting_automation` (строка `targeting` = `{"geo_locations":{"countries":["US"]},"age_min":18,"age_max":65}`). Записать, что ответ GET добавил сам (ключи, `advantage_audience` 0/null/отсутствует). Затем `manual plan` для него: должен отказать про `advantage_audience`.
- Порядок списков: тот же GET через минуту, сравнить порядок `countries` и `publisher_platforms`.
- `age_range` после выключения расширения (шаг 6 на `G2`): есть ли ключ `age_range` в ответе. Если есть - записать: `manual check` для возраста даст РАЗБОР, пока `age_range` не убрать вручную.
- `updated_time` без правок: GET через час, без записей с нашей стороны. Сравнить: меняется ли сам.
- Тревога: если после правки `advantage_audience` стал 1 - `manual check` печатает «ТРЕВОГА: ...». Записать, появлялась ли тревога и при каком действии.
- Enhancements: на тестовом объявлении (если есть) `manual plan` с `enhancements_off` и ручное выключение; записать, какие ключи `creative_features_spec` и `contextual_multi_ads` отдаёт GET после OPT_OUT, и отвечает ли `manual check` «совпало» или «данных нет».
- Выгрузка активности для сверки: GET `https://graph.facebook.com/v23.0/act_<ACT_ID>/activities?fields=event_time,event_type,translated_event_type,actor_name,object_id` → CSV для `sverka`.

## Шаг 4a. Проба замены группы (replace_adset) одной командой

Проба - `python3 -m metaexec.probe`. Она работает только в тестовой кампании: имя начинается с «TEST », status = PAUSED, кампания из этого кабинета. Предохранители перед каждым POST: POST только в группу этой кампании, в объявление такой группы или в `<группа>/copies`; POST в кампанию или кабинет - отказ; статус кампании не пишется никогда.

`--config` - настоящий config.json. Ключ `"test_accounts"` (список `act_N`, необязательный, по умолчанию пусто) вписывает владелец. `--account` должен быть в этом списке, иначе отказ до чтения токена и до сети. Из настоящего config пробе переносятся: `protected` клиентов с этим кабинетом (проверяются перед каждым POST) и STOP-файлы настоящего `data_dir` (общий `STOP` и `STOP.<клиент>` клиентов с этим кабинетом) - если любой есть, POST не уходит. Боевой журнал пробе не нужен и не трогается; свой config и журнал пробы создаются в `--workdir`.

Подготовка в Ads Manager тестового кабинета:
- кампания `TEST Honor 2212` в PAUSED, без клиентов; кампания всё время на паузе;
- в ней группа `<ADSET_ID>` с 1-3 объявлениями (объявления создаются вручную, без API);
- платёжного метода в тестовом кабинете нет (кабинет без карты).

Запуск (новая пустая папка; токен не печатать):
```
python3 -m metaexec.probe --config <TEST_CONFIG> --token-file <TOKEN_FILE> --account act_<ACT_ID> --campaign <CAMPAIGN_ID> --adset <ADSET_ID> --workdir <PROBE_DIR> [--api-version v23.0]
```

Что делает проба, по шагам:
1. Снимок: статусы кампании и группы, возраст, объявления.
2. Если группа сама на PAUSED - включается (под паузой кампании показа нет).
3. Два прогона одной командой, каждый в своей папке `<PROBE_DIR>/run1` и `<PROBE_DIR>/run2` (свой config и журнал; окно первого часа суток в пробе выключено):
   - run1: замена с сужением возраста (`age_min` + 1) без обрыва;
   - run2: на том же adset, с новым id предложения: искусственный обрыв сразу после паузы старой группы, повтор - РАЗБОР (повтор ничего не включает и не копирует), затем проба сама откатывает старую группу в ACTIVE (включение старой в тестовой кампании на паузе - действие пробы), новая остаётся на PAUSED.
4. Сверка: старая на PAUSED и возраст не менялся; новая ACTIVE с новым возрастом; объявления копии.
5. Откат: новая на PAUSED, старая в исходный status. Кампания не трогается.
6. `<PROBE_DIR>/probe.log` (без токена); в конце строка `ИТОГ: OK` или `ИТОГ: FAIL: <причина>`.

Группа без объявлений: проба отказывает до первого POST (оба прогона проверяют замену с объявлениями). Чтобы пройти пробу, группа должна быть с 1-3 объявлениями (см. выше).

В логе отдельно печатается: есть ли `attribution_spec` у копии, и что стало со статусами, креативом и `effective_object_story_id` объявлений копии.

Обрывы и повтор. После пробы, прежде чем считать OK:
- повтор той же команды с тем же `--workdir` не запускается (папка не пустая); для повтора - новый `--workdir`;
- обрыв проверяет сама проба (прогон run2); отдельно вручную: оборвать процесс (Ctrl+C) в середине замены, затем `python3 -m metaexec --config <TEST_CONFIG> --token-file <TOKEN_FILE> replace <proposal>.json --live --hash <X>` для того же предложения - повтор ничего не включает и не копирует, итог РАЗБОР, без второй копии;
- повтор уже начатой замены не спрашивает приёмку (берёт её из журнала). Включение новой только при свежем GET старой: PAUSED, как в снимке, бюджет тоже; иначе РАЗБОР.
- окно замен в боевом кабинете: запуск только в первый час суток кабинета (`window`); в пробе оно выключено.
- отложенные сверки (только в боевой авто-очереди): через 5 мин, 1 ч и 24 ч после `replace_done` читаются новая и старая группы; при расхождении новой или двух ACTIVE - пауза своей новой и `replace_review`. Для пробы это не проверяется: сверки выполняет `auto-queue`, см. INSTALL.md 8b.
- тревога владельцу (OWNER-ALERT) в пробе не проверяется: инструмент сам никуда не шлёт, файл надо читать (INSTALL.md 8b).

Записать `probe.log` целиком (без токена) и ИТОГ.

Что не покрывает проба: rename, pause кампании, budget - в этой команде не делаются. Проверяются отдельно (порядок и исполнитель - по решению владельца; см. вопрос в отчёте).

## Таблица: что сохранить и что смотреть

| Файл | Ответ | Что смотреть |
|---|---|---|
| `step1-campaign.json` | POST кампании | `id`, `status` = PAUSED |
| `step2-adset-g1.json` | POST группы | `id`, ошибки о полях (если есть - текст ошибки) |
| `<шаг>-before.json` | GET до | `targeting`, `updated_time` - эталон |
| `<шаг>-after.json` | GET после правки | `targeting` совпадает с `to`; что дописал Ads Manager |
| `<шаг>-rollback.json` | GET после возврата | `targeting` совпадает с `before` (порядок списков может отличаться) |
| вывод `manual plan` и `manual check` | инструкции, строки «совпало», «ещё не сделано», РАЗБОР, ТРЕВОГА | текст целиком |
| `step5-g3-get.json` | GET группы G3 | появился ли `advantage_audience` и его значение (0/null/нет ключа) |
| порядок списков (через минуту) | ответ | стабилен ли порядок |
| `age_range` после выключения | ответ | появился ли ключ |
| `updated_time` через час | ответ | меняется ли без наших записей |
| activities CSV | выгрузка | названия событий (`event_type`) для `sverka` |

## Уборка

- В ACTIVE ничего не переводить ни на одном шаге. Всё остаётся в PAUSED.
- Кампанию и группы удалить руками в Ads Manager (не через API).
- Удалить токен-файл `<TOKEN_FILE>` (или оставить только до конца проверки, по решению владельца).
- В `test-config.json` вернуть `live` = `false`.
- Записать результат в DEVLOG/Jira, без токена и без настоящих id.
