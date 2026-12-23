#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN_DIR="${HOME}/.local/bin"
APP_DIR="${HOME}/.local/share/applications"
ICON_DIR="${HOME}/.local/share/icons/hicolor/scalable/apps"

mkdir -p "${BIN_DIR}" "${APP_DIR}" "${ICON_DIR}"

chmod +x "${PROJECT_DIR}/flipper_login.py"
chmod +x "${PROJECT_DIR}/flipper_login/helper.py"
chmod +x "${PROJECT_DIR}/scripts/emergency_restore.sh"

# Install CLI launcher wrapper in ~/.local/bin/flipper-login
cat > "${BIN_DIR}/flipper-login" <<EOF
#!/usr/bin/env bash
exec python3 "${PROJECT_DIR}/flipper_login.py" "\$@"
EOF
chmod +x "${BIN_DIR}/flipper-login"

# Install icon and desktop entry pointing to the wrapper
cp "${PROJECT_DIR}/assets/flipper-login.svg" "${ICON_DIR}/flipper-login.svg"
sed "s|^Exec=.*|Exec=${BIN_DIR}/flipper-login|" \
    "${PROJECT_DIR}/flipper-login.desktop" > "${APP_DIR}/flipper-login.desktop"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "${APP_DIR}" || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t "${HOME}/.local/share/icons/hicolor" || true
fi

echo "Installed Flipper Login!"
echo "  Launcher: ${BIN_DIR}/flipper-login"
echo "  Desktop:  ${APP_DIR}/flipper-login.desktop"
echo "  Icon:     ${ICON_DIR}/flipper-login.svg"
echo ""
echo "You can now launch 'Flipper Login' from your Ubuntu app menu or run:"
echo "  ${BIN_DIR}/flipper-login"
