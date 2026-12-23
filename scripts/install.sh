#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN_DIR="${HOME}/.local/bin"
APP_DIR="${HOME}/.local/share/applications"
ICON_SVG_DIR="${HOME}/.local/share/icons/hicolor/scalable/apps"
ICON_PNG_DIR="${HOME}/.local/share/icons/hicolor/256x256/apps"
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "${HOME}/Desktop")"

mkdir -p "${BIN_DIR}" "${APP_DIR}" "${ICON_SVG_DIR}" "${ICON_PNG_DIR}"

chmod +x "${PROJECT_DIR}/flipper_login.py"
chmod +x "${PROJECT_DIR}/flipper_login/helper.py"
chmod +x "${PROJECT_DIR}/scripts/emergency_restore.sh"

# Install CLI launcher wrapper in ~/.local/bin/flipper-login
cat > "${BIN_DIR}/flipper-login" <<EOF
#!/usr/bin/env bash
exec python3 "${PROJECT_DIR}/flipper_login.py" "\$@"
EOF
chmod +x "${BIN_DIR}/flipper-login"

# Install icons
cp "${PROJECT_DIR}/assets/flipper-login.svg" "${ICON_SVG_DIR}/flipper-login.svg"
if [ -f "${PROJECT_DIR}/icon.png" ]; then
    cp "${PROJECT_DIR}/icon.png" "${ICON_PNG_DIR}/flipper-login.png"
    ICON_PATH="${ICON_PNG_DIR}/flipper-login.png"
else
    ICON_PATH="${ICON_SVG_DIR}/flipper-login.svg"
fi

# Create clean .desktop entry for the Applications menu
cat > "${APP_DIR}/flipper-login.desktop" <<EOF
[Desktop Entry]
Name=Flipper Login
Comment=Log in to Ubuntu using your Flipper Zero instead of a password
Exec=${BIN_DIR}/flipper-login
Icon=${ICON_PATH}
Terminal=false
Type=Application
Categories=Settings;Security;
Keywords=flipper;zero;u2f;fido;login;pam;passwordless;security;
StartupWMClass=io.github.grouvya.FlipperLogin
EOF
chmod 644 "${APP_DIR}/flipper-login.desktop"

# Also create trusted Desktop shortcut if Desktop folder exists
if [ -d "${DESKTOP_DIR}" ]; then
    cp "${APP_DIR}/flipper-login.desktop" "${DESKTOP_DIR}/flipper-login.desktop"
    chmod 755 "${DESKTOP_DIR}/flipper-login.desktop"
    if command -v gio >/dev/null 2>&1; then
        gio set "${DESKTOP_DIR}/flipper-login.desktop" metadata::trusted true 2>/dev/null || true
    fi
fi

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q "${APP_DIR}" || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -f -t "${HOME}/.local/share/icons/hicolor" || true
fi

echo "Installed Flipper Login!"
echo "  Launcher: ${BIN_DIR}/flipper-login"
echo "  App Menu: ${APP_DIR}/flipper-login.desktop"
echo "  Desktop:  ${DESKTOP_DIR}/flipper-login.desktop"
echo "  Icon:     ${ICON_PATH}"

# Auto-detect GNOME Shell and install the companion GNOME Shell extension
if command -v gnome-shell >/dev/null 2>&1 || [ -d /usr/share/gnome-shell ]; then
    if [ -x "${PROJECT_DIR}/gnome-extension/install-extension.sh" ]; then
        echo ""
        echo "GNOME Shell detected — installing companion GNOME Shell extension..."
        "${PROJECT_DIR}/gnome-extension/install-extension.sh"
    fi
fi
