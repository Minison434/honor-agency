# Установка (ПК, WSL, пользователь agents)

1. Скопировать папку проекта в `/srv/agents/sobytiya`.
2. Ключ Paperclip (значение никуда не печатать):
```
mkdir -p -m 700 ~/.config/sobytiya
(umask 077; cat > ~/.config/sobytiya/paperclip.key)   # вставить ключ, Enter, Ctrl+D
```
3. Конфиг:
```
cd ~/sobytiya && cp config.example.json config.json
```
Проверить порт в `api`, `key_file`. Ненужных клиентов выключить: `"enabled": false`.
4. Тесты: `timeout 600 python3 -B -m unittest discover -s tests -t .` (должно быть `OK`).
5. Пометить нынешнее: `python3 -m sobytiya --prinyat-tekushchee`
6. Пробный запуск: `python3 -m sobytiya --dry-run`
7. Включить: в `config.json` поставить `"live": true`.
8. Cron (`crontab -e`):
```
*/10 * * * * cd /srv/agents/sobytiya && timeout 5m /usr/bin/python3 -m sobytiya --once >> data/cron.log 2>&1
```

## Приём из чатов (priyom)
1. В `config.json`, раздел `priyom`: вписать рабочие чаты (`"stretch": ["stretch/telegram/ИМЯ"]`) и имена наших так, как они стоят в поле `from`.
2. `python3 -m priyom --prinyat-tekushchee --hvost 24`
3. `python3 -m priyom --dry-run`, посмотреть срез и задачу.
4. `"priyom": {"live": true}`, выключить `"sources": {"prosby": false}`.
5. Cron:
```
*/10 * * * * cd /srv/agents/sobytiya && timeout 5m /usr/bin/python3 -m priyom --once >> data/priyom.log 2>&1
```

## Откат
Убрать строку из crontab. Созданные задачи закрыть в Paperclip. `data/state.json` не удалять, иначе нужен снова шаг 5.
