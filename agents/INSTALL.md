# Установка инструкций агентов

Инструкции собираются из ROLE.md и COMMON.md, ID агентов берутся из config.json.

## Таблица роль -> агент

| папка | имя в Paperclip | ключ в config.json | плейсхолдер |
|---|---|---|---|
| teamlead | Тимлид | teamlead | {{ID_TEAMLEAD}} |
| strategist | Стратег | strategist | {{ID_STRATEGIST}} |
| buyer | Байер | buyer | {{ID_BUYER}} |
| report-analyst | Аналитик отчётов | report-analyst | {{ID_REPORT_ANALYST}} |
| creative-analyst | Аналитик креативов | creative-analyst | {{ID_CREATIVE_ANALYST}} |
| recon | Аналитик-разведчик | recon | {{ID_RECON}} |
| designer | Дизайнер | designer | {{ID_DESIGNER}} |
| copywriter | Копирайтер | copywriter | {{ID_COPYWRITER}} |
| lead-scout | Скаут заявок | lead-scout | {{ID_LEAD_SCOUT}} |
| presale | Пресейл | presale | {{ID_PRESALE}} |

company_id (компания в Paperclip) - ключ company_id, плейсхолдер {{COMPANY_ID}}.

## Шаги

1. Скопировать config.example.json в config.json и заполнить company_id и id всех 10 агентов из своего Paperclip.

```bash
cd ~/honor-agency/agents
cp config.example.json config.json
# заполнить company_id и agents в config.json
```

2. Собрать инструкции. Результат в build/<роль>/AGENTS.md. Ошибка с кодом 2 - нет config.json или он не читается. Код 1 - в файле остался {{ (не заполнен ID).

```bash
./build.sh
```

3. Бэкап старых файлов, раскладка по агентам, проверка cmp. Путь бэкапа запомнить для отката.

```bash
set -e
cd ~/honor-agency/agents
ROLES="teamlead strategist buyer report-analyst creative-analyst recon designer copywriter lead-scout presale"
CO=$(python3 -c 'import json; print(json.load(open("config.json"))["company_id"])')
DST=~/.paperclip/instances/default/companies/$CO/agents
B=~/honor/_backup_agents/$(date +%Y%m%d-%H%M)
mkdir -p "$B"
for r in $ROLES; do
  ID=$(python3 -c 'import json,sys; print(json.load(open("config.json"))["agents"][sys.argv[1]])' "$r")
  d="$DST/$ID/instructions"
  mkdir -p "$B/$ID" "$d"
  if [ -f "$d/AGENTS.md" ]; then cp -p "$d/AGENTS.md" "$B/$ID/AGENTS.md"; fi
  cp "build/$r/AGENTS.md" "$d/AGENTS.md"
  cmp "build/$r/AGENTS.md" "$d/AGENTS.md"
done
echo "бэкап: $B"
```

4. Общие файлы клиентов. Создаются, только если их ещё нет. Содержимое заполняет тот, кто ведёт агентство: решения (Стратег) и режимы клиентов (формат в resheniya.example.md и rezhimy.example.md).

```bash
mkdir -p ~/honor/clients/_obshee
[ -f ~/honor/clients/_obshee/resheniya.md ] || printf '# Решения (ведёт Стратег)\n\n| дата | решение | источник |\n|---|---|---|\n' > ~/honor/clients/_obshee/resheniya.md
[ -f ~/honor/clients/_obshee/rezhimy.md ] || printf '# Режимы клиентов\n\n' > ~/honor/clients/_obshee/rezhimy.md
```

5. Проверка размера: каждый AGENTS.md не больше 120 строк.

```bash
for r in $ROLES; do
  ID=$(python3 -c 'import json,sys; print(json.load(open("config.json"))["agents"][sys.argv[1]])' "$r")
  f="$DST/$ID/instructions/AGENTS.md"
  n=$(wc -l < "$f")
  [ "$n" -le 120 ] || echo "больше 120 строк: $f ($n)"
done
```

6. Откат. Подставить путь бэкапа из шага 3 и выполнить тем же циклом.

```bash
B=~/honor/_backup_agents/ГГГГММДД-ЧЧММ
for r in $ROLES; do
  ID=$(python3 -c 'import json,sys; print(json.load(open("config.json"))["agents"][sys.argv[1]])' "$r")
  d="$DST/$ID/instructions"
  if [ -f "$B/$ID/AGENTS.md" ]; then cp -p "$B/$ID/AGENTS.md" "$d/AGENTS.md"; cmp "$B/$ID/AGENTS.md" "$d/AGENTS.md"; fi
done
```

## Заметки

- Расписания (Тимлид раз в день, Стратег пн и чт 11:30) инструкциями не создаются, их настраивает тот, кто ставит агентов.
- Агентам нужны права на папки клиентов (~/honor/clients/<клиент>), особенно на запись в 04_kreativy и 05_otchety. Нет прав - агент скажет Тимлиду.
- Инструменты с лимитами этими инструкциями не ставятся.
- Paperclip (file-sync) может вернуть старый текст. После первого запуска агента открыть его AGENTS.md и проверить.
- Уже открытые карточки с вопросами инструкции не закрывают.
- Инструкции не содержат ни ID компании, ни ID агентов: они только в config.json, который в репозиторий не коммитится.
