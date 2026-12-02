#!/usr/bin/env bash
set -euo pipefail

PLUGIN_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
LRELEASE="${1:-${LRELEASE:-lrelease}}"

if (( $# > 0 )); then shift; fi

if [[ "$LRELEASE" == lrelease ]]; then
    for tool in lrelease lrelease6 lrelease-qt6 lrelease-qt5 lrelease-qt4; do
        if command -v "$tool" >/dev/null 2>&1; then
            LRELEASE="$tool"
            break
        fi
    done
fi

if ! command -v "$LRELEASE" >/dev/null 2>&1; then
    echo "No Qt translation compiler found. Add lrelease to PATH or set LRELEASE to its executable path." >&2
    exit 1
fi
"$LRELEASE" -version

# Accept both separate locale arguments and the old quoted locale list.
LOCALES=()
for argument in "$@"; do
    read -r -a items <<< "$argument"
    LOCALES+=("${items[@]}")
done
if (( ${#LOCALES[@]} == 0 )); then
    for catalog in "$PLUGIN_DIR"/i18n/QGisImajnetPlugin_*.ts; do
        locale="${catalog##*/QGisImajnetPlugin_}"
        LOCALES+=("${locale%.ts}")
    done
fi

for locale in "${LOCALES[@]}"; do
    catalog="$PLUGIN_DIR/i18n/QGisImajnetPlugin_${locale}.ts"
    echo "Compiling: $catalog"
    "$LRELEASE" "$catalog" -qm "${catalog%.ts}.qm"
done
