# Установка и запуск honor-otvet

Всё из папки проекта. Python 3.10+, ничего ставить не нужно.

## 1. Токен

Положить токен в файл и закрыть права:

    mkdir -p ~/.config/honor-otvet
    umask 077 && printf '%s\n' 'TOKEN' > ~/.config/honor-otvet/token
    chmod 600 ~/.config/honor-otvet/token

Токен в логи, статус и журнал не попадает. Не класть его в репозиторий (`token*` уже в `.gitignore`).

## 2. config.json

Скопировать пример: `cp config.example.json config.json` (сам `config.json` в git не попадает). Указать свои `page_id` и `ig_username` и заполнить `ig_user_id` (цифры аккаунта Instagram). Пока пусто, `check` и `run` отказывают.

Для пробы ограничить круг людей: `"test_only": ["IGSID-тестового-аккаунта"]`. Пустой список - отвечать всем.

## 3. Проверка

    python3 -m otvet check

Должно быть `ok`. Если там `текст analiz: … байт, предел 1000` - текст длиннее предела Meta. `check` тогда выходит с 1, и `live: true` не запустится. Текст не править автоматически: решение за владельцем.

## 4. Проба без отправки

`live` оставить `false`:

    python3 -m otvet run --once
    python3 -m otvet status

В выводе будет `было бы отправлено: <правило> <хэш>`. Отправок нет, журнал не пишет intent.

## 5. Включение

Только когда текст не длиннее 1000 байт, `ig_user_id` заполнен, `test_only` задан на тестовый аккаунт:

1. В `config.json` поставить `"live": true`.
2. Запуск вручную: `python3 -m otvet run --once`. При первом запуске пишется `enabled` - старые сообщения не трогаются.
3. Проверить `status.md` и `data/journal.jsonl` (только хэши).
4. Расширить `test_only` или очистить его (`[]`) - только после проверки.

## 6. cron

Раз в минуту, с таймаутом:

    * * * * * cd /path/to/honor-otvet && timeout 5m python3 -m otvet run --once >>data/cron.log 2>&1

`/path/to/honor-otvet` заменить на реальный путь. Замок `data/lock` не даст двум проходам работать одновременно.

## STOP и остановка

- Остановить сразу: создать пустой файл `STOP` рядом с `config.json` (или в `data/`). Следующий проход ничего не делает и выключает `live` в журнале.
- Возобновить: удалить `STOP`, вернуть `live: true` и запустить `run --once`. Первый запуск после STOP снова пишет `enabled`, старые сообщения не трогаются.
- Denied (Meta запрещает отвечать посторонним): после проверки приложения удалить `data/denied` вручную.
- Пауза по лимиту: `data/pause_until` - файл даты; удалить, если пауза не нужна.

## Забыть человека

    python3 -m otvet delete-person IGSID

Удаляет его из `data/guide_wants.jsonl` и пишет `forget`. Сеть не используется. То же делает `zhdut`: убирает человека из `data/zhdut.json` и `data/zhdut-out.json`.

## Zhdut и бот «Управляющий»

`zhdut` пишет короткий текст с новыми пунктами. Бот «Управляющий» шлёт файлы `.txt` из своей папки `outbox` владельцу. `BOT_HOME` по умолчанию `~/honor-bot`.

Cron, раз в 30 минут:

    */30 * * * * cd /path/honor-otvet && timeout 5m python3 -m otvet zhdut --outbox /home/<bot-user>/honor-bot/outbox >>data/zhdut.log 2>&1

- Файлы в outbox создаются с правами 0640. Если пользователь токена (запускает cron) и пользователь бота разные, outbox нужен общий группой: папка с setgid, оба пользователя в одной группе, чтобы бот читал и переносил файлы.
- Токен Meta боту не давать: бот получает только готовые `.txt`.
- Cron не ставится автоматически, его добавляет владелец.

## Тесты (разработка)

Тесты не ходят во внешнюю сеть: фейковый сервер на 127.0.0.1.

    mkdir -p /dev/shm/otvet-$$
    TMPDIR=/dev/shm/otvet-$$ PYTHONDONTWRITEBYTECODE=1 nice -n 15 timeout 10m python3 -m unittest discover -s tests
    rm -rf /dev/shm/otvet-$$

Проверка, что защиты действительно работают (мутации):

    TMPDIR=/dev/shm/otvet-$$ PYTHONDONTWRITEBYTECODE=1 timeout 10m python3 tests/mutate.py
