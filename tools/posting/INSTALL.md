# Установка и запуск (WSL, пользователь svc)

## 1. Копирование

Скопировать папку `tools/posting` в `/srv/svc/honor-posting`. Python 3.12 или новее, ничего ставить не надо.

## 2. Meta: приложение, доступы, аккаунт

1. В Business Manager создать приложение и системного пользователя.
2. Дать системному пользователю доступ к Facebook Page с правом создания контента.
3. Instagram-аккаунт сделать professional и привязать к этой Page.
4. Права системного пользователя: `pages_manage_posts`, `pages_read_engagement`, `pages_show_list`, `pages_read_user_content`, `instagram_basic`, `instagram_content_publish`, `business_management` (если Meta потребует).

## 3. Токен

```
mkdir -p ~/.config/honor-posting
nano ~/.config/honor-posting/token      # вставить токен, одна строка
chmod 600 ~/.config/honor-posting/token
```

Файл с правами, которые дают доступ группе или всем, программа не читает.

## 4. Настройки

Скопировать пример: `cp config.example.json config.json` (сам `config.json` в git не попадает). В `config.json` заполнить:

- `page_id` - id Facebook Page (строка из цифр);
- `ig_user_id` - id Instagram-аккаунта (строка из цифр);
- `live` оставить `false` до первой проверки.

## 5. План и картинки

Положить `plan.json` и картинки в `plan/`. Формат - в `README.md`.

```
cd /srv/svc/honor-posting
python3 -m posting check          # проверка без сети
python3 -m posting approve --by ИМЯ   # ввести первые 8 символов plan_sha256
python3 -m posting run --once     # при live: false - только печать «было бы опубликовано»
```

Проверить печать. Затем поставить в `config.json` `"live": true` и снова `run --once` вручную. Только после этого включать cron.

## 6. Cron

```
mkdir -p data
crontab -e
```

Строка:

```
*/10 * * * * cd /srv/svc/honor-posting && /usr/bin/python3 -m posting run --once >> data/cron.log 2>&1
```

В WSL cron должен работать. Варианты:

- systemd: `[boot] systemd=true` в `/etc/wsl.conf`, затем `sudo systemctl enable --now cron`;
- без systemd: `sudo service cron start` после каждого старта WSL.

WSL должен стартовать после включения ПК (запуск WSL при входе в Windows или задача в планировщике Windows). Иначе cron не работает, пока WSL не запущен.

## 7. Остановка и отключение

- Приостановить: `touch /srv/svc/honor-posting/STOP`. Запуск перестанет делать сетевые вызовы; снять - `rm STOP`.
- Выключить совсем: в `config.json` поставить `"live": false`, убрать строку из `crontab -e`.
- Отозвать доступ: отозвать токен системного пользователя в Business Manager и удалить `~/.config/honor-posting/token`.

## 8. Что смотреть

- `status.md` - состояние после каждого запуска, раздел «Нужен человек».
- `data/cron.log` - вывод cron.
- `python3 -m posting status` - то же из журнала, без сети.
