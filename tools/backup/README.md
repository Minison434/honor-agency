# Копия Paperclip и honor (backup.py)

Скрипт резервной копии `backup.py` и юниты systemd для двух пользователей (`agents`, `svc`). Копия хранит файлы источников и дамп базы Paperclip, каждый объект проверяется по sha256.

Команды: `run`, `verify`, `restore`, `rotate`, `status`, а также `status --file` для проверки файлов статуса.

Документация:
- docs/BACKUP.md: формат хранения, команды, проверки, юниты, файл статуса.

## Статус

Каждый запуск пишет файл статуса (`status_file` в конфиге). Проверить один или несколько файлов можно так:

    python3 -I backup.py status --file <путь к status.json> [<путь> ...]

Подробности и поля файла: docs/BACKUP.md, раздел «Файл статуса (status_file)».

## Тесты

    cd <репо> && TMPDIR=/dev/shm/honor-nad nice -n 15 python3 -I -m unittest discover -s tests -t .
