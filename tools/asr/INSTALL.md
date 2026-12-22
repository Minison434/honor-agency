# asr: расшифровка голосовых

Скрипт: `asr_new.py`. Тесты: `python3 -m unittest -v test_asr_new` (без numpy и faster_whisper).

## Установка (под пользователем operator)
1. Скопировать `asr_new.py` в `$HOME/asr/asr_new.py`.
2. Модель уже в кеше, ничего не качать. ffmpeg должен быть в PATH.
3. Папка `/srv/honor-inbox/_asr` должна существовать. Скрипт её не создаёт, без неё код 2.
4. Ручной запуск: `$HOME/asr/venv/bin/python $HOME/asr/asr_new.py --inbox /srv/honor-inbox --max-minutes 20`

## Cron (crontab пользователя operator, время машины local)
```
25 */2 * * * nice -n 10 $HOME/asr/venv/bin/python $HOME/asr/asr_new.py --inbox /srv/honor-inbox >> $HOME/asr/cron.log 2>&1
40 8 * * *   nice -n 10 $HOME/asr/venv/bin/python $HOME/asr/asr_new.py --inbox /srv/honor-inbox >> $HOME/asr/cron.log 2>&1
```

## Коды и поведение
- 0: ок (в том числе если уже идёт другой экземпляр: замок `$HOME/asr/lock`).
- 2: нет `_asr`.
- 1: не загрузилась модель или другая ошибка запуска.
- Выход: `_asr/<чат>/<id>.txt`, строка `[язык длительность_с] текст`, UTF-8.
- Готовый txt пропускается. Если есть `$ASR_CACHE/<id>.txt` (по умолчанию `$HOME/asr/out`), он копируется без распознавания.
- Ошибка файла: `<id>.err` (по одной строке на неудачу, только тип ошибки). После 3 ошибок файл не трогаем.
- Переменная `ASR_CACHE` задаёт папку кеша (`--cache-dir` важнее).
- Лимит `--max-minutes` (20): новые файлы после него не начинаются.
