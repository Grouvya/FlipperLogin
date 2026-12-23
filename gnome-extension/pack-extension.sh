#!/usr/bin/env bash
set -euo pipefail

UUID="flipper-login@grouvya.github.io"
EXT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="${EXT_ROOT}/${UUID}"
OUT_ZIP="${EXT_ROOT}/${UUID}.shell-extension.zip"

echo "Compiling GSettings schema..."
glib-compile-schemas "${SRC_DIR}/schemas"

rm -f "${OUT_ZIP}"

if command -v gnome-extensions >/dev/null 2>&1; then
    gnome-extensions pack "${SRC_DIR}" \
        --force \
        --out-dir="${EXT_ROOT}" \
        --extra-source=detector.js \
        --extra-source=icons \
        --schema=schemas/org.gnome.shell.extensions.flipper-login.gschema.xml
    echo "Packed GNOME Shell Extension bundle: ${OUT_ZIP}"
else
    (cd "${SRC_DIR}" && zip -r "${OUT_ZIP}" .)
    echo "Packed zip bundle: ${OUT_ZIP}"
fi
