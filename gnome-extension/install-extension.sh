#!/usr/bin/env bash
set -euo pipefail

UUID="flipper-login@grouvya.github.io"
EXT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="${EXT_ROOT}/${UUID}"
DEST_DIR="${HOME}/.local/share/gnome-shell/extensions/${UUID}"

echo "Compiling GSettings schema..."
glib-compile-schemas "${SRC_DIR}/schemas"

echo "Installing GNOME Shell extension to ${DEST_DIR}..."
rm -rf "${DEST_DIR}"
mkdir -p "${DEST_DIR}"
cp -r "${SRC_DIR}/." "${DEST_DIR}/"

if command -v gnome-extensions >/dev/null 2>&1; then
    gnome-extensions enable "${UUID}" 2>/dev/null || true
fi

echo ""
echo "Installed Flipper Login GNOME Shell Extension (${UUID})!"
echo "  Location: ${DEST_DIR}"
echo "  Note: On Wayland, log out and log back in (or lock/re-login once) if GNOME Shell"
echo "        hasn't discovered the new extension yet, then run:"
echo "          gnome-extensions enable ${UUID}"
