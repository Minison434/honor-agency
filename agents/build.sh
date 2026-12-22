#!/usr/bin/env bash
# Собирает build/<роль>/AGENTS.md = ROLE.md + пустая строка + COMMON.md,
# потом подставляет ID из конфига ${AGENCY_CONFIG:-config.json}.
# Коды выхода: 2 - нет или не читается конфиг, 1 - в файле остался {{ (не заполнен ID).
set -euo pipefail
cd "$(dirname "$0")"
CONFIG="${AGENCY_CONFIG:-config.json}"
ROLES="teamlead strategist buyer report-analyst creative-analyst recon designer copywriter lead-scout presale"

if [ ! -f "$CONFIG" ]; then
  echo "build.sh: нет конфига $CONFIG. Скопируйте config.example.json в config.json и заполните ID." >&2
  exit 2
fi

for r in $ROLES; do
  mkdir -p "build/$r"
  { cat "$r/ROLE.md"; echo; cat COMMON.md; } > "build/$r/AGENTS.md"
done

python3 - "$CONFIG" $ROLES <<'PY'
import json, sys

cfg_path, roles = sys.argv[1], sys.argv[2:]
try:
    with open(cfg_path, encoding="utf-8") as f:
        cfg = json.load(f)
except (OSError, ValueError) as e:
    print(f"build.sh: не читается {cfg_path}: {e}", file=sys.stderr)
    sys.exit(2)

subst = {"{{COMPANY_ID}}": cfg.get("company_id", "")}
for role, uid in cfg.get("agents", {}).items():
    subst["{{ID_" + role.upper().replace("-", "_") + "}}"] = uid

bad = []
for role in roles:
    path = f"build/{role}/AGENTS.md"
    with open(path, encoding="utf-8") as f:
        text = f.read()
    for ph, val in subst.items():
        text = text.replace(ph, val)
    if "{{" in text:
        bad.append(path)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)

if bad:
    print("build.sh: в файлах остался незаполненный плейсхолдер {{ (проверьте ID в конфиге):", file=sys.stderr)
    for p in bad:
        print("  " + p, file=sys.stderr)
    sys.exit(1)
print("build.sh: собрано в build/<роль>/AGENTS.md")
PY
