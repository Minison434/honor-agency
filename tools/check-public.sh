#!/usr/bin/env bash
# Проверка публичного репозитория перед публикацией.
# Использование: tools/check-public.sh <файл со списком запретных слов> [--history]
# Файл со словами в репозиторий не кладут: держите его вне репозитория.
# Значения находок не печатаются, для слов печатается только номер строки списка.
# --history: дополнительно проверяет все blob'ы истории, сообщения коммитов и email авторов.
# Код выхода: 0 чисто, 1 есть находки, 2 неверный запуск.
#
# ИСКЛЮЧЕНИЯ. Всё, что допущено, перечислено здесь, каждое с пояснением.
#
# 1. Не проверяются вовсе: LICENSE.
#    Это официальные тексты лицензий, их не правят.
#
# 2. Конструкции act_ в тексте (в копии строки перед поиском слов из списка стираются,
#    без учёта регистра: ACT_SINCE_DEFAULT в коде — служебное, не id):
#    act_0{6,}[0-9]{0,3}  нулевой пример id (act_000000000001), вымышленный;
#    act_[0-9]{1,4}       короткий вымышленный id: до 4 цифр, дальше не цифра;
#    act_ без цифр после  служебные: код (ACT_SINCE_*, ACT_STATE_FILE), act_<цифры>, act_[0-9]+, act_A.
#    Настоящие длинные id (act_ и 12-17 цифр без 000000) не стираются и ловятся.
#
# 3. Двоичные файлы (BIN_RE ниже, *.png, *.woff2 и т.п.):
#    не проверяются на числа, телефоны, почту, IP и UUID;
#    слова короче 5 символов в них не ищутся (случайные совпадения в сжатых данных).
#    Слова из списка от 5 символов, пути /home и /root и токены в них ищутся.
#
# 4. Допуски в текстовых файлах (как было в прежних проверках):
#    IPv4: 127.0.0.1;
#    почта: noreply@anthropic.com, *@users.noreply.github.com, *@example.com/org/net;
#    числа от 9 цифр: если в них есть 000000 (нулевые примеры), и номера статей
#    в адресах справок Facebook (www и en-gb .facebook.com/business/help) и WhatsApp (faq.whatsapp.com);
#    телефоны: если в них есть 000000;
#    UUID: 00000000-0000-0000-0000-0000000000NN (нулевые примеры).
#
# 5. Длинное (U+2014) и среднее (U+2013) тире проверяются только в *.md.
#    Остальное (код, json, txt) тире не проверяет.
#
# 6. Слово traffic без учёта регистра и значение OUTCOME_TRAFFIC стираются из копии текстовых файлов
#    перед поиском слов из списка: это английское слово и код. Похожие слова без «ic»
#    по-прежнему ловятся по списку.
#
# 7. Токены: значения, начинающиеся с EAATESTSECRET, вымышленные (тесты), не считаются находкой.
#    Остальные строки, похожие на токен, ловятся как раньше. Такие же токены стираются
#    перед поиском длинных чисел (цифры в вымышленном токене не считаются числом).

export LC_ALL=C.UTF-8

here=$(cd "$(dirname "$0")" && pwd) || exit 2
ROOT=$(git -C "$here" rev-parse --show-toplevel 2>/dev/null) || ROOT=$(dirname "$here")

# пункт 1: не проверяются вовсе
SKIP_RE='^LICENSE$'
# пункт 3: двоичные файлы
BIN_RE='\.(png|jpg|jpeg|gif|ico|woff|woff2|ttf|otf)$'

ZAPRET="${1:-}"
HISTORY=0
shift 2>/dev/null
for a in "$@"; do
  case "$a" in
    --history) HISTORY=1 ;;
    *) echo "неизвестный аргумент" >&2; exit 2 ;;
  esac
done
if [ -z "$ZAPRET" ] || [ ! -r "$ZAPRET" ]; then
  echo "нужен аргумент: файл со списком запретных слов (вне репозитория)" >&2
  exit 2
fi
ZAPRET=$(cd "$(dirname "$ZAPRET")" && pwd)/$(basename "$ZAPRET")

TMPD=$(mktemp -d) || exit 2
trap 'rm -rf "$TMPD"' EXIT
FIND="$TMPD/findings"
: > "$FIND"
COPY="$TMPD/copy"

# подпись проверки путей собрана из кусков, чтобы сам скрипт не давал находку
PATH_LABEL="пути /home/<имя> и /r""oot/"
DASH_LABEL="длинное и среднее тире (*.md)"

add() { printf '%s\t%s\n' "$1" "$2" >> "$FIND"; }

# стирает конструкции пункта 2 (вход и выход построчно, номера строк сохраняются)
strip_known() {
  sed -E -e 's/OUTCOME_TRAFFIC//gI' -e 's/traffic//gI' \
         -e 's/act_0{6,}[0-9]{0,3}//gI' \
         -e 's/act_[0-9]{1,4}([^0-9]|$)/\1/gI' \
         -e 's/act_([^0-9]|$)/\1/gI'
}

# scan_file <файл> <как показывать> <проверять ссылки: 0|1>
scan_file() {
  local f="$1" where="$2" links="$3" ln m k w dir path target digits resolved bin=0

  if [[ "$where" =~ $BIN_RE ]]; then bin=1; fi

  if [ "$bin" = 0 ]; then
    # IPv4, кроме 127.0.0.1
    grep -anoE '\b([0-9]{1,3}\.){3}[0-9]{1,3}\b' "$f" 2>/dev/null | while IFS=: read -r ln m; do
      [ "$m" = "127.0.0.1" ] || add "IPv4 (кроме 127.0.0.1)" "$where:$ln"
    done

    # почта, кроме разрешённых (пункт 4)
    # Исключения узкие: в тестовых URL userinfo "good.com@good.com" и "shop.example.ru@evil.com" (это не почта). Стирается ровно эти подстроки, больше ничего.
    sed -e 's/good\.com@good\.com//g' -e 's/shop\.example\.ru@evil\.com//g' "$f" 2>/dev/null | grep -anoE '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}' 2>/dev/null | while IFS=: read -r ln m; do
      case "$m" in
        noreply@anthropic.com|*@users.noreply.github.com|*@example.com|*@example.org|*@example.net) ;;
        *) add "почта (кроме разрешённых)" "$where:$ln" ;;
      esac
    done

    # числа от 9 цифр подряд; номера статей справок (пункт 4) и нулевые примеры с 000000 не считаются
    sed -E -e 's#https://((www|en-gb)\.facebook\.com/business/help|faq\.whatsapp\.com)/[0-9]+#URL#g' \
           -e 's/EAATESTSECRET[A-Za-z0-9]*//g' "$f" \
      | grep -anoE '[0-9]{9,}' | while IFS=: read -r ln m; do
      case "$m" in
        *000000*) ;;
        *) add "длинные числа от 9 цифр" "$where:$ln" ;;
      esac
    done

    # телефоны: +цифры с пробелами, скобками, дефисами; нулевые примеры пропускаем
    grep -anoE '\+[0-9][0-9 ()-]{8,}[0-9]' "$f" 2>/dev/null | while IFS=: read -r ln m; do
      digits=$(printf '%s' "$m" | tr -cd '0-9')
      case "$digits" in
        *000000*) ;;
        *) add "телефоны" "$where:$ln" ;;
      esac
    done

    # UUID, кроме нулевых примеров (пункт 4)
    grep -anoE '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}' "$f" 2>/dev/null | while IFS=: read -r ln m; do
      case "$m" in
        00000000-0000-0000-0000-0000000000[0-9][0-9]) ;;
        *) add "UUID (кроме нулевых)" "$where:$ln" ;;
      esac
    done
  fi

  # строки, похожие на токены (значение не печатается); проверяются и в двоичных
  grep -anoE 'EAA[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|[0-9]{6,12}:[A-Za-z0-9_-]{35}' "$f" 2>/dev/null | while IFS=: read -r ln m; do
    case "$m" in
      EAATESTSECRET*) ;;
      *) add "токены" "$where:$ln: похоже на токен (длина ${#m})" ;;
    esac
  done

  # пути /home/<имя> и /r[o]ot/ (запись регэкспа такая, чтобы скрипт сам себя не ловил); в двоичных тоже
  grep -anE '/home/[A-Za-z0-9_]|/r[o]ot/' "$f" 2>/dev/null | cut -d: -f1 | while read -r ln; do
    add "$PATH_LABEL" "$where:$ln"
  done

  # запретные слова из внешнего списка, без учёта регистра (сами слова не печатаются).
  # Поиск идёт по копии: в текстовых файлах из неё стёрты конструкции пункта 2.
  if [ "$bin" = 1 ]; then cp -- "$f" "$COPY"; else strip_known < "$f" > "$COPY"; fi
  k=0
  while IFS= read -r w || [ -n "$w" ]; do
    k=$((k + 1))
    case "$w" in ''|'#'*) continue ;; esac
    # в двоичных слова короче 5 символов не ищем (пункт 3)
    if [ "$bin" = 1 ] && [ "${#w}" -lt 5 ]; then continue; fi
    grep -qi -F -- "$w" "$COPY" 2>/dev/null || continue
    grep -ani -F -- "$w" "$COPY" 2>/dev/null | cut -d: -f1 | while read -r ln; do
      add "запретные слова из внешнего списка" "$where:$ln: запретное слово (строка $k списка)"
    done
  done < "$ZAPRET"

  # длинное тире (U+2014) и среднее (U+2013), только в *.md (пункт 6)
  case "$where" in
    *.md)
      grep -an $'\xe2\x80\x94\|\xe2\x80\x93' "$f" 2>/dev/null | cut -d: -f1 | while read -r ln; do
        add "$DASH_LABEL" "$where:$ln"
      done
      ;;
  esac

  # внутренние ссылки в markdown (только для рабочего дерева)
  if [ "$links" = 1 ]; then
    case "$f" in
      *.md)
        dir=$(dirname "$f")
        grep -anoE '\]\([^)]+\)' "$f" 2>/dev/null | while IFS=: read -r ln m; do
          target=${m#](}; target=${target%)}
          case "$target" in
            http://*|https://*|mailto:*|'#'*|'') continue ;;
          esac
          path=${target%%#*}
          [ -e "$dir/$path" ] && continue
          add "битые внутренние ссылки" "$where:$ln: битая ссылка: $path"
        done
        ;;
    esac
  fi
}

CHECKS=(
  "IPv4 (кроме 127.0.0.1)"
  "почта (кроме разрешённых)"
  "длинные числа от 9 цифр"
  "телефоны"
  "UUID (кроме нулевых)"
  "токены"
  "$PATH_LABEL"
  "запретные слова из внешнего списка"
  "битые внутренние ссылки"
  "$DASH_LABEL"
)

count_files=0
count_objects=0

# рабочее дерево
cd "$ROOT" || exit 2
FILES=$(git -C "$ROOT" ls-files --cached --others --exclude-standard 2>/dev/null)
if [ -z "$FILES" ]; then
  FILES=$(find . -type f -not -path './.git/*' -not -path '*/.venv/*' -not -path '*/.browsers/*' \
    -not -path '*/__pycache__/*' -not -path '*/.pytest_cache/*' | sed 's|^\./||')
fi
FILES=$(printf '%s\n' "$FILES" | grep -v -E "$SKIP_RE" | grep -v '^$')
while IFS= read -r f; do
  [ -f "$ROOT/$f" ] || continue
  count_files=$((count_files + 1))
  scan_file "$ROOT/$f" "$f" 1
done <<< "$FILES"

# история
if [ "$HISTORY" = 1 ]; then
  if ! git -C "$ROOT" rev-parse --git-dir >/dev/null 2>&1; then
    echo "--history: это не git-репозиторий" >&2
    exit 2
  fi
  git -C "$ROOT" rev-list --all --objects < /dev/null | awk '!seen[$1]++' > "$TMPD/objs"
  while read -r sha path; do
    [ "$(git -C "$ROOT" cat-file -t "$sha" < /dev/null 2>/dev/null)" = blob ] || continue
    count_objects=$((count_objects + 1))
    [ -n "$path" ] || path="(без имени)"
    git -C "$ROOT" cat-file -p "$sha" < /dev/null > "$TMPD/blob"
    scan_file "$TMPD/blob" "$sha:$path" 0
  done < "$TMPD/objs"

  # сообщения коммитов и email авторов и коммитеров
  git -C "$ROOT" log --all --format='%H' < /dev/null > "$TMPD/commits"
  while read -r c; do
    git -C "$ROOT" log -1 --format='%B' "$c" < /dev/null > "$TMPD/msg"
    scan_file "$TMPD/msg" "коммит $c:сообщение" 0
    git -C "$ROOT" log -1 --format='%ae%n%ce' "$c" < /dev/null > "$TMPD/mail"
    scan_file "$TMPD/mail" "коммит $c:email" 0
  done < "$TMPD/commits"
fi

problems=0
report() {
  local items
  items=$(awk -F'\t' -v c="$1" '$1==c {print "  " $2}' "$FIND" | sort -u)
  if [ -n "$items" ]; then
    echo "FAIL: $1"
    printf '%s\n' "$items"
    problems=$((problems + 1))
  else
    echo "OK:   $1"
  fi
}

for c in "${CHECKS[@]}"; do
  report "$c"
done

summary="проверено файлов: $count_files"
if [ "$HISTORY" = 1 ]; then summary="$summary, blob истории: $count_objects"; fi
echo "$summary, проблем: $problems"
[ "$problems" -eq 0 ] || exit 1
exit 0
