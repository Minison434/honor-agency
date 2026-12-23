# posting: публикация постов по утверждённому плану

Программа публикует посты из `plan/` на одну Facebook Page и на один Instagram-аккаунт (professional, привязан к этой Page). Больше ни на какие страницы и аккаунты она не пишет: план с чужим `facebook_page_id` или `instagram_id` отказывается до любого запроса в сеть.

Стек: Python 3.12, только стандартная библиотека, тесты `unittest`. Живых запросов в тестах нет: Graph подменяется поддельным HTTP-сервером на 127.0.0.1.

## Что делает

- `check` - проверяет конфиг, план, хэши картинок и подписей, JPEG, лимиты Instagram. Печатает посты и предупреждения о повторном id (см. ниже). Сети нет, журнал не пишет.
- `approve` - ручное утверждение плана. Только в терминале (tty). Пишет `plan/approve.json`.
- `run --once` - один проход: решает, что публиковать сейчас, отправляет, пишет журнал и `status.md`.
- `status` - состояние из журнала, сети нет.

Команды вызываются так: `python3 -m posting [--config PATH] <команда>`. По умолчанию `config.json` из текущей папки.

## Файлы

- `config.json` - настройки (см. ниже). Относительные пути - от папки `config.json`.
- `plan/plan.json` - список постов. `plan/*.jpg` - картинки. `plan/approve.json` - утверждение.
- `data/journal.jsonl` - журнал действий (одна JSON-строка на событие, с fsync). `data/lock` - замок. `data/pause_until` - пауза после лимита Meta. `data/cron.log` - вывод cron.
- `status.md` - рядом с `config.json`, после каждого запуска. Без токенов, подписей, `approved_by` и тел ответов.
- `STOP` - файл рядом с `config.json` или в `data/`. Если есть, запуск ничего не делает, а перед каждым POST останавливается.

## config.json

Ровно эти ключи, лишние и повторяющиеся - отказ:

- `live` - `true` или `false` (только bool). При `false` `run` только печатает «было бы опубликовано: ...», без сети, без токена и без записи в журнал.
- `api_version` - например `v27.0`.
- `token_file` - путь к токену системного пользователя. Права файла без доступа группе и остальным (`chmod 600`), иначе отказ.
- `plan_dir`, `data_dir` - папки.
- `page_id`, `ig_user_id` - строки из цифр. Должны совпадать с `facebook_page_id` и `instagram_id` в плане.
- `ig_image_source` - `page_photo` (картинку для Instagram грузим на Page как неопубликованное фото и берём ссылку из поля `images`) или `base_url`.
- `base_url` - только `https://`. Обязателен при `ig_image_source = base_url`. Тогда Instagram берёт файл `base_url/<имя файла>`; перед созданием контейнера программа скачивает его БЕЗ токена и сверяет sha256.

Адрес Graph в конфиг не выносится (`https://graph.facebook.com`).

## Формат плана

`plan.json`:

```json
{
  "facebook_page_id": "...",
  "instagram_id": "...",
  "posts": [
    {"id": "post-1", "time": "2026-12-23 10:00", "platforms": ["facebook", "instagram"],
     "file": "post-1.jpg", "caption": "...", "sha256": "<hex картинки>",
     "caption_sha256": "<hex UTF-8 подписи>"}
  ]
}
```

- `id` - уникальный, только `a-z`, `0-9`, дефис. Id должен быть новым навсегда: нельзя повторять его между планами и переиспользовать после done/blocked/skipped, даже с другой картинкой или подписью.
- `time` - по Киеву (Europe/Kyiv).
- `file` - только имя файла внутри `plan/`, без путей и симлинков.
- `sha256` и `caption_sha256` проверяются всегда. Менять картинку или подпись без пересчёта хэшей нельзя: план не пройдёт проверку.
- Картинка читается один раз, и именно эти проверенные байты отправляются.
- `approve.json`: `plan_sha256` = sha256 сырых байт `plan.json`, плюс `approved_at`, `approved_by`. Любое изменение `plan.json` после утверждения отменяет утверждение: `run` отказывает целиком, без сети.

Ограничения картинок и подписей:

- Файл: Facebook и Instagram при `page_photo` - до 4 МБ; Instagram при `base_url` - до 8 МБ.
- Только JPEG (SOF0/SOF1/SOF2), 1 или 3 компоненты. CMYK, MPO и другие SOF - отказ.
- Instagram: ширина 320..1440, пропорция от 4:5 до 1.91:1, подпись до 2200 символов, до 30 хэштегов (`#`), до 20 упоминаний (`@`).
- Любой плохой пост - отказ всего плана, ни на одну площадку ничего не уходит.

## Правила run --once

Порядок: STOP → конфиг, план, утверждение → пауза → `live: false` (только печать) → сеть.

- Состояние ведётся на паре (пост, площадка). `done`, `blocked`, `skipped` - окончательные, их программа не трогает.
- **Дубль:** если на этой площадке уже есть `done` с тем же `caption_sha256` и `sha256` под другим id, пост получает `blocked` (дубль).
- **Повторный id:** если в журнале по паре (id, площадка) есть `done`, `blocked` или `skipped` с другим `sha256` или `caption_sha256`, чем в текущем плане, пост молча не публикуется. `check`, `approve` и `run` печатают «ВНИМАНИЕ: id <id> уже использован в журнале (<площадка>), этот пост не будет опубликован, дайте новый id». `run` пишет эту строку и в `status.md` в «Нужен человек». Журнал не читается - `check` печатает строку об этом и продолжает работу.
- **Расписание:** пост «пора», когда now ≥ time. За один запуск - не больше одного поста (обе его площадки). Между разными постами минимум 3 часа: считаются `ts` последних `intent`, `container`, `publish_intent`, `done` других id.
- **Опоздание:** если пост опоздал больше чем на 6 часов, площадки в состоянии «нет отправки», «intent Instagram» и «контейнер создан, publish не было» получают `skipped` (без запросов к Meta). Незавершённые `fb_intent` и `publish` разбираются всегда.
- **Три ошибки подряд** на паре (пост, площадка) (без учёта лимитов и STOP) - `blocked`. Ошибки другого поста на счёт не идут.
- **Поиск перед первой отправкой:** последние 30 дней страницы/аккаунта. Если такая подпись уже есть - `blocked` («уже есть на странице»). Если поиск не удался - ничего не отправляется.
- **Неясный исход** (обрыв, таймаут, 5xx, код 1/2, ответ без id): сразу проверяется поиск. Если поста нет - ничего не пишем, на следующем запуске это станет `blocked` (unclear). Повторного POST на публикацию при неясном исходе не будет никогда.
- **Лимит Meta** (429, коды 4/17/32/613/80001/80002, подкоды 2207042/2207051): пауза в `data/pause_until` (по заголовку `X-Business-Use-Case-Usage`, иначе 60 мин; для 2207042 - 6 часов), запуск заканчивается.
- **Токен** (коды 190/200/10): запуск заканчивается с кодом 1.

Коды выхода `run`: `0` - норма (в том числе пауза, STOP, ожидание); `1` - отказ (конфиг, план, утверждение, журнал, токен); `2` - в этом запуске появился новый `blocked` или `skipped`.

## Что делать, если пост в blocked

Человек смотрит страницу или аккаунт.

- Если пост уже опубликован (или есть такая же подпись) - ничего не делать, статус уже верный.
- Если поста нет - дать посту новый `id` в `plan.json` (например `post-1b`), перенести картинку под новое имя, пересчитать `sha256` и `caption_sha256`, заново `approve`, затем `run --once`. Старый id больше не использовать (см. «Повторный id»).

## Ограничения

- `approve` защищает от случайного запуска, но не от того, кто имеет доступ под тем же пользователем (он может сам написать `approve.json`).
- «Две страницы» понимается как одна Facebook Page и один Instagram-аккаунт. Других адресов программа не знает и не принимает.
- Журнал - единственный источник правды. Не редактировать его руками.
- Удалений, правок, комментариев и сообщений в коде нет. Graph принимает только заданные `page_id` и `ig_user_id`: POST - `{page_id}/photos`, `{ig_user_id}/media`, `{ig_user_id}/media_publish`; GET - `{page_id}`, `{page_id}/feed`, `{ig_user_id}/media` и одиночный числовой id (контейнер/фото). Всё остальное - `ValueError` до сети.

## Сверено с документацией Meta (22.12.2026)

- https://developers.facebook.com/docs/graph-api/reference/page/photos/ - POST `/{page}/photos`, `source`/`url`, `caption`, `published`; ответ `id`, `post_id`; права `pages_manage_posts`, `pages_read_engagement`, `pages_show_list`, задача `CREATE_CONTENT`; фото до 4 МБ; `published=false` хранится около 24 ч.
- https://developers.facebook.com/docs/graph-api/reference/page/feed и https://developers.facebook.com/docs/pages-api/posts - feed: `message`, `created_time`; нужно ещё `pages_read_user_content`.
- https://developers.facebook.com/docs/graph-api/reference/page - поле `access_token` только для имеющих роль на странице; может требоваться `business_management`.
- https://developers.facebook.com/docs/instagram-platform/content-publishing - media → media_publish; статус не чаще раза в минуту до 5 минут; URL должен быть публичным.
- https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media - только JPEG, 8 МБ, 4:5..1.91:1, ширина 320..1440, 2200 символов / 30 хэштегов / 20 `@`; контейнер живёт 24 ч; до 400 контейнеров в сутки; права `instagram_basic`, `instagram_content_publish`, `pages_read_engagement`.
- https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-container - статусы EXPIRED, ERROR, FINISHED, IN_PROGRESS, PUBLISHED.
- https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media_publish и .../ig-user/content_publishing_limit - лимит: в документации противоречие, 50 или 100 за 24 ч (нам хватает с запасом).
- https://developers.facebook.com/docs/graph-api/overview/rate-limiting - коды 4, 17, 32, 613, 80001, 80002.
- https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/error-codes - подкоды 2207042, 2207008, 2207027, 2207052.

## НЕ подтверждено

- Заголовок `Authorization: Bearer` для `/{page}/photos` и остальных Page-вызовов: показан в документации только для IG media/media_publish.
- Точный способ получить page token системным пользователем через `GET /{page}?fields=access_token`.
- Какой токен нужен Instagram: в документации то Page, то User.
- Ссылка CDN из поля `images` как `image_url` для Instagram: ни разрешения, ни запрета в документации не нашли (terms просмотрены не полностью). Срок жизни ссылки не описан, годность фото с `published=false` как источника не описана. Поэтому это не гарантированно надёжный путь: ссылка берётся свежая, прямо перед созданием контейнера. Если Meta отвечает 9004 или 2207052, или есть сомнения - `ig_image_source = "base_url"` со своим https-хостингом. Проверить на первом живом посте.

## Тесты

```
cd tools/posting && timeout 10m python3 -m unittest discover -s tests
```

Поддельный сервер `tests/fakemeta.py` отдаёт feed, photos, media, media_publish, статусы контейнера и фото, умеет обрывать соединение до и после выполнения, отдавать 4xx/5xx, лимит и 190. Сценарии покрывают обрыв на каждом шаге, «падение процесса» после каждой записи журнала и повторный запуск с проверкой: не больше одной публикации на площадку.
