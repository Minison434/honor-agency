# metaguard: установка

## Что это
Раз в сутки читает данные по кабинетам Meta (Graph API, только GET) и пишет отчёт в папку на диске.
Никуда ничего не отправляет. Ни пишет, ни меняет кампании.

## Порядок установки
0. Скопировать `config.example.json` в `config.json` и заполнить (кабинеты, пояса, эталоны). `config.json` не коммитить.
1. Копирование файлов (см. ниже).
2. Токен и папка данных (см. ниже).
3. Проверка systemd в WSL.
4. Тесты от `honor`.
5. Установка юнитов и `daemon-reload`.
6. Пробный запуск сервиса, журнал, содержимое папки данных.
7. Только потом включение таймера.

## 1. Копирование файлов
Если копируем повторно, сначала сохранить свой `config.json` (там пояса и эталоны):
```
sudo cp /opt/honor/metaguard/config.json /opt/honor/metaguard-config.keep.json
```
Копирование:
```
sudo mkdir -p /opt/honor/metaguard && sudo cp -r <папка проекта>/. /opt/honor/metaguard/ && sudo chown -R honor:honor /opt/honor/metaguard
```
После повторного копирования вернуть свой конфиг:
```
sudo cp /opt/honor/metaguard-config.keep.json /opt/honor/metaguard/config.json && sudo chown honor:honor /opt/honor/metaguard/config.json
```

## 2. Токен и папка данных
- Токен лежит в `/opt/honor/meta.token` (владелец `honor`, права 600). Токен в командах и в отчётах не выводить.
- Выходные файлы будут в `/opt/honor/metaguard-data/<ГГГГ-ММ-ДД>/`.

## 3. Проверка systemd в WSL
В `/etc/wsl.conf` должно быть:
```
[boot]
systemd=true
```
После правки: `wsl --shutdown` из Windows, потом открыть WSL. Проверить: `systemctl is-system-running` (ответ `running` или `degraded`, ок).

## 4. Тесты
От пользователя `honor`:
```
sudo -u honor sh -c 'cd /opt/honor/metaguard && timeout 300 python3 -m unittest discover -s tests -t .'
```
Должно быть `OK`. Не `OK`, дальше не идти.

## 5. Установка юнитов
```
sudo cp /opt/honor/metaguard/systemd/metaguard.service /opt/honor/metaguard/systemd/metaguard.timer /etc/systemd/system/
sudo systemctl daemon-reload
```

## 6. Пробный запуск
```
sudo systemctl start metaguard.service
journalctl -u metaguard -n 50
ls /opt/honor/metaguard-data
```
В journalctl должна быть одна строка: папка, число тревог и ошибок сбора.
Код 1 (юнит `failed`) не поломка, а значит «часть не собрана»: смотреть `svodka.md` в папке дня.

## 7. Включение таймера
Только после удачного пробного запуска:
```
sudo systemctl enable --now metaguard.timer
systemctl list-timers metaguard.timer
```
Таймер запускается каждый день в 07:00 UTC. Если WSL был выключен в 07:00, запуск произойдёт при следующем старте (`Persistent=true`).

## Выходные файлы
В `/opt/honor/metaguard-data/<дата>/`:
- `svodka.md`: сводка по кабинетам, человеческим языком;
- `guard.json`: все находки (проверки, ошибки сбора, изменения настроек);
- `metrics.json`: сырые цифры по периодам, группам, бюджетам, пикселю;
- `snapshot.json`: снимок настроек, с ним сравнивается следующий запуск.

## Настройка config.json
- `timezone`: пояс кабинета, например `"Europe/Kyiv"`. Если задан и не совпадает с Meta, будет тревога. Если `null`, в отчёте будет информация с поясом из Meta.
- `etalons`: эталоны по группам (adset_id). Пример:
```
"etalons": {"<adset_id>": {"age_min": 21, "age_max": 40, "countries": ["UA"], "platforms": {"instagram": ["stream", "story", "reels"]}}}
```
Без эталона проверка сравнивает с настройкой группы, такие находки идут как «ВНИМАНИЕ».
- `mode`: `full` означает действие «чинить нам»; `observe`: «сообщить владельцу».
- `watch_only`: `true`, кабинет только наблюдаем: в заголовке сводки и в `guard.json` действие «только наблюдаем», в сводке нет советов «проверить завтра» и «чинить». По умолчанию `false`. В `config.example.json` включено у кабинетов school, bakery, 9primers (примеры вымышленные).
- `after_run` (необязательно): список argv, например `["/usr/bin/python3","/opt/honor/honor-bridge/run.py","--config","/opt/honor/honor-bridge/config.json"]`. Запускается после записи файлов отчёта, без shell, таймаут 120 с, при коде 0 и 1 (при коде 2 не запускается). Ошибка хука не меняет код выхода metaguard; причина (`after_run: код N` или тип ошибки) пишется в journalctl. Откат: убрать ключ `after_run` из config.json.
- Старые имена поясов Meta понимаются так: `Europe/Kiev` = `Europe/Kyiv`. Неизвестный пояс, даты считаются по UTC, в отчёте предупреждение.

## Что считается (важное для чтения сводки)
- Расход сравнивается по среднему расходу за день с показами (дни без показов не учитываются). Если в прошлом периоде меньше 4 дней с показами, только информация «сравнивать рано».
- Правка группы внутри периода определяется по `updated_time` из Meta. Метка меняется от любой правки группы, не только возрастной.
- Автоулучшения, один сигнал на кабинет: «включены у N объявлений: <что включено и сколько>». Список объявлений (id, название, какие функции) лежит в `guard.json`, ключ `items`.
- Audience Network меньше 1% расхода группы: информация, не тревога (доля пишется в факте).
- Автоплейсмент без эталона площадок: информация; с эталоном: предупреждение.
- Пиксель у группы без активных объявлений: если есть другие конверсии: информация; если пиксель пустой (кроме PageView) или не из списка пикселей кабинета: предупреждение. У групп с объявлениями: тревога, как раньше.
- Группы с целью «визиты в профиль» (PROFILE_VISIT) в результатах не считаются: в сводке стоит пометка «переписки Meta не считает».

## Обновление установки
1. Сохранить свой `config.json` (см. раздел 1).
2. Повторить копирование файлов (раздел 1) и вернуть свой конфиг.
3. Поле `watch_only` в `config.json` при обновлении с сохранённым старым конфигом надо добавить руками тем кабинетам, которые только наблюдаем (`"watch_only": true`, см. `config.example.json`). Без него они пойдут как обычные «сообщить владельцу».
4. Тесты от `honor` (раздел 4): должно быть `OK`.
5. `sudo systemctl start metaguard.service`, проверить журнал (раздел 6).
Юниты (`metaguard.service`, `metaguard.timer`) не менялись, их заново ставить не надо.


## Коды выхода
- `0`: всё собрано;
- `1`: были ошибки сбора (файлы всё равно записаны; юнит `failed`, это «часть не собрана», смотреть `svodka.md`);
- `2`: ошибка конфига или токена (файлов нет, в stderr короткое сообщение).

## Откат
```
sudo systemctl disable --now metaguard.timer
sudo rm /etc/systemd/system/metaguard.service /etc/systemd/system/metaguard.timer
sudo systemctl daemon-reload
sudo rm -rf /opt/honor/metaguard
```
Данные `/opt/honor/metaguard-data` удалить по желанию.
