#!/usr/bin/env bash
set -euo pipefail

PLUGIN_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PLUGIN_DIR"

PYLUPDATE=""
for tool in pylupdate6 pylupdate5 pylupdate4; do
    if command -v "$tool" >/dev/null 2>&1; then
        PYLUPDATE="$tool"
        break
    fi
done

if [[ -z "$PYLUPDATE" ]]; then
    echo "No PyQt extraction tool found. Add pylupdate6, pylupdate5 or pylupdate4 to PATH." >&2
    exit 1
fi
echo "Extracting translations with $PYLUPDATE"

LOCALES=(en)
for argument in "$@"; do
    read -r -a items <<< "$argument"
    LOCALES+=("${items[@]}")
done
for catalog in i18n/QGisImajnetPlugin_*.ts; do
    locale="${catalog#i18n/QGisImajnetPlugin_}"
    LOCALES+=("${locale%.ts}")
done
SOURCES=()
while IFS= read -r -d '' source; do
    SOURCES+=("$source")
done < <(find . \( -type d \( -name bin -o -name resources -o -name __pycache__ -o -name .venv \) -prune \) -o \( -type f \( -name '*.py' -o -name '*.ui' \) -print0 \))

fill_english_translations() {
    python3 - "$1" <<'PY'
import re
import sys
from pathlib import Path

path = Path(sys.argv[1])
lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
source_re = re.compile(r"^(\s*)<source>(.*)</source>\s*$")
unfinished_re = re.compile(r"^(\s*)<translation type=\"unfinished\"\s*/>\s*$")
out = []
filled = 0
i = 0
while i < len(lines):
    line = lines[i]
    source_match = source_re.match(line.rstrip("\n"))
    unfinished_match = (
        unfinished_re.match(lines[i + 1].rstrip("\n")) if i + 1 < len(lines) else None
    )
    if source_match and unfinished_match:
        source = source_match.group(2)
        out.append(line if line.endswith("\n") else line + "\n")
        out.append(
            f"{unfinished_match.group(1)}<translation>{source}</translation>\n"
        )
        filled += 1
        i += 2
        continue
    out.append(line if line.endswith("\n") else line + "\n")
    i += 1

if filled:
    path.write_text("".join(out), encoding="utf-8")
    print(f"Filled {filled} English source translation(s) in {path}")
PY
}

while IFS= read -r locale; do
    catalog="i18n/QGisImajnetPlugin_${locale}.ts"
    if [[ ! -f "$catalog" ]]; then
        printf '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE TS>\n<TS version="2.0" language="%s" sourcelanguage="en"/>\n' "$locale" > "$catalog"
    fi
    if [[ "$PYLUPDATE" == pylupdate6 ]]; then
        "$PYLUPDATE" --no-obsolete --ts "$catalog" "${SOURCES[@]}"
    else
        "$PYLUPDATE" -noobsolete "${SOURCES[@]}" -ts "$catalog"
    fi
    if [[ "$locale" == "en" ]]; then
        fill_english_translations "$catalog"
    fi
done < <(printf '%s\n' "${LOCALES[@]}" | sort -u)
