#!/usr/bin/env bash
set -euo pipefail

APP_NAME="flipper-login"
VERSION="1.2.1"
EXT_UUID="flipper-login@grouvya.github.io"
EXT_SRC="gnome-extension/${EXT_UUID}"
APP_DIR="AppDir"
DEB_DIR="$(mktemp -d /tmp/${APP_NAME}-deb.XXXXXX)"
trap 'rm -rf "${DEB_DIR}"' EXIT

echo "Starting build process for ${APP_NAME} v${VERSION} (GTK4 + Libadwaita + GNOME Extension)..."

rm -rf "${APP_DIR}" "${APP_NAME}_"*"_all.deb"

# 1. Prepare AppDir structure
mkdir -p "${APP_DIR}/usr/bin"
mkdir -p "${APP_DIR}/usr/lib/${APP_NAME}/assets"
mkdir -p "${APP_DIR}/usr/share/applications"
mkdir -p "${APP_DIR}/usr/share/icons/hicolor/256x256/apps"
mkdir -p "${APP_DIR}/usr/share/icons/hicolor/scalable/apps"

cp flipper_login.py "${APP_DIR}/usr/lib/${APP_NAME}/"
cp -r flipper_login "${APP_DIR}/usr/lib/${APP_NAME}/"
cp assets/flipper-login.svg "${APP_DIR}/usr/lib/${APP_NAME}/assets/"
rm -rf "${APP_DIR}/usr/lib/${APP_NAME}/flipper_login/__pycache__"
chmod 755 "${APP_DIR}/usr/lib/${APP_NAME}/flipper_login.py"
chmod 755 "${APP_DIR}/usr/lib/${APP_NAME}/flipper_login/helper.py"
chmod 755 "${APP_DIR}/usr/lib/${APP_NAME}/flipper_login/unplug_lock.py"

cat <<'EOF' > "${APP_DIR}/usr/bin/flipper-login"
#!/bin/sh
exec python3 /usr/lib/flipper-login/flipper_login.py "$@"
EOF
chmod 755 "${APP_DIR}/usr/bin/flipper-login"

cp flipper-login.desktop "${APP_DIR}/usr/share/applications/flipper-login.desktop"
cp icon.png "${APP_DIR}/usr/share/icons/hicolor/256x256/apps/${APP_NAME}.png"
cp icon.svg "${APP_DIR}/usr/share/icons/hicolor/scalable/apps/${APP_NAME}.svg"
cp icon.png "${APP_DIR}/.DirIcon"

cat <<'EOF' > "${APP_DIR}/AppRun"
#!/bin/sh
SELF=$(readlink -f "$0")
HERE=$(dirname "$SELF")
exec python3 "$HERE/usr/lib/flipper-login/flipper_login.py" "$@"
EOF
chmod 755 "${APP_DIR}/AppRun"

# 2. Prepare Debian (.deb) package
echo "Preparing .deb package structure..."
mkdir -p "${DEB_DIR}/DEBIAN"
mkdir -p "${DEB_DIR}/usr/bin"
mkdir -p "${DEB_DIR}/usr/lib/${APP_NAME}/assets"
mkdir -p "${DEB_DIR}/usr/share/applications"
mkdir -p "${DEB_DIR}/usr/share/icons/hicolor/256x256/apps"
mkdir -p "${DEB_DIR}/usr/share/icons/hicolor/scalable/apps"
mkdir -p "${DEB_DIR}/usr/share/pixmaps"
mkdir -p "${DEB_DIR}/usr/share/gnome-shell/extensions/${EXT_UUID}"
mkdir -p "${DEB_DIR}/etc/udev/rules.d"

cat <<EOF > "${DEB_DIR}/DEBIAN/control"
Package: ${APP_NAME}
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: all
Maintainer: Grouvya <grouvya@gmail.com>
Homepage: https://github.com/Grouvya/FlipperLogin
Depends: python3 (>= 3.10), python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1, libpam-u2f, pamu2fcfg, pkexec | policykit-1
Description: Passwordless Ubuntu login using Flipper Zero U2F and PAM
 Flipper Login is a native GTK4 + Libadwaita desktop application and companion
 GNOME Shell extension that lets you unlock Ubuntu (GDM login screen, lock
 screen, sudo, Polkit, and TTY) by pressing OK on your Flipper Zero's built-in
 FIDO U2F app instead of typing your password, with automatic PAM backups and
 real-time settings sync.
EOF

cat <<'EOF' > "${DEB_DIR}/DEBIAN/postinst"
#!/bin/sh
set -e

DESKTOP_FILE="/usr/share/applications/flipper-login.desktop"
EXT_UUID="flipper-login@grouvya.github.io"
SYS_EXT_DIR="/usr/share/gnome-shell/extensions/${EXT_UUID}"

if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload-rules >/dev/null 2>&1 || true
    udevadm trigger --subsystem-match=hidraw >/dev/null 2>&1 || true
fi

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications >/dev/null 2>&1 || true
fi

if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor >/dev/null 2>&1 || true
fi

# Locate active desktop user
REAL_USER="${SUDO_USER:-}"
if [ -z "$REAL_USER" ] || [ "$REAL_USER" = "root" ]; then
    REAL_USER=$(logname 2>/dev/null || true)
fi
if [ -z "$REAL_USER" ] || [ "$REAL_USER" = "root" ]; then
    REAL_USER=$(awk -F: '$3 >= 1000 && $3 != 65534 {print $1; exit}' /etc/passwd)
fi

if [ -n "$REAL_USER" ]; then
    USER_HOME=$(getent passwd "$REAL_USER" | cut -d: -f6)
    USER_UID=$(id -u "$REAL_USER")
    DBUS_ADDR="unix:path=/run/user/$USER_UID/bus"

    # 1. Create trusted Desktop shortcut
    if [ -f "$DESKTOP_FILE" ]; then
        DESKTOP_DIR=""
        if command -v xdg-user-dir >/dev/null 2>&1; then
            DESKTOP_DIR=$(su -s /bin/sh "$REAL_USER" -c 'xdg-user-dir DESKTOP' 2>/dev/null || true)
        fi
        if [ -z "$DESKTOP_DIR" ] || [ ! -d "$DESKTOP_DIR" ]; then
            DESKTOP_DIR="$USER_HOME/Desktop"
        fi
        if [ -d "$DESKTOP_DIR" ]; then
            TARGET="$DESKTOP_DIR/flipper-login.desktop"
            cp "$DESKTOP_FILE" "$TARGET"
            chown "$REAL_USER:$REAL_USER" "$TARGET"
            chmod 755 "$TARGET"
            if command -v gio >/dev/null 2>&1; then
                su -s /bin/sh "$REAL_USER" -c "DBUS_SESSION_BUS_ADDRESS='$DBUS_ADDR' gio set '$TARGET' metadata::trusted true" >/dev/null 2>&1 || true
            fi
        fi
    fi

    # 2. Auto-detect GNOME Shell and enable the bundled GNOME Shell extension
    if command -v gnome-shell >/dev/null 2>&1 || [ -d /usr/share/gnome-shell ]; then
        if [ -d "$SYS_EXT_DIR" ]; then
            # Remove any stale user-local copy so it never shadows the updated system .deb extension
            USER_EXT_DIR="$USER_HOME/.local/share/gnome-shell/extensions/${EXT_UUID}"
            if [ -d "$USER_EXT_DIR" ]; then
                rm -rf "$USER_EXT_DIR"
            fi

            if command -v gnome-extensions >/dev/null 2>&1; then
                su -s /bin/sh "$REAL_USER" -c "DBUS_SESSION_BUS_ADDRESS='$DBUS_ADDR' gnome-extensions enable '${EXT_UUID}'" >/dev/null 2>&1 || true
            fi

            # Also ensure enabled in user GSettings so it activates automatically on next Wayland login
            if command -v gsettings >/dev/null 2>&1; then
                su -s /bin/sh "$REAL_USER" -c "DBUS_SESSION_BUS_ADDRESS='$DBUS_ADDR' python3 - <<'PYEOF'
import ast, subprocess
uuid = 'flipper-login@grouvya.github.io'
res = subprocess.run(['gsettings', 'get', 'org.gnome.shell', 'enabled-extensions'], capture_output=True, text=True)
if res.returncode == 0:
    raw = res.stdout.strip()
    xs = [] if raw.startswith('@as') else ast.literal_eval(raw)
    if uuid not in xs:
        xs.append(uuid)
        subprocess.run(['gsettings', 'set', 'org.gnome.shell', 'enabled-extensions', repr(xs)], check=False)
PYEOF" >/dev/null 2>&1 || true
            fi
        fi
    fi
fi

exit 0
EOF
chmod 755 "${DEB_DIR}/DEBIAN/postinst"

cat <<'EOF' > "${DEB_DIR}/DEBIAN/prerm"
#!/bin/sh
set -e

EXT_UUID="flipper-login@grouvya.github.io"

if [ "$1" = "remove" ] || [ "$1" = "purge" ]; then
    REAL_USER="${SUDO_USER:-}"
    if [ -z "$REAL_USER" ] || [ "$REAL_USER" = "root" ]; then
        REAL_USER=$(logname 2>/dev/null || true)
    fi
    if [ -z "$REAL_USER" ] || [ "$REAL_USER" = "root" ]; then
        REAL_USER=$(awk -F: '$3 >= 1000 && $3 != 65534 {print $1; exit}' /etc/passwd)
    fi
    if [ -n "$REAL_USER" ]; then
        USER_HOME=$(getent passwd "$REAL_USER" | cut -d: -f6)
        USER_UID=$(id -u "$REAL_USER")
        DBUS_ADDR="unix:path=/run/user/$USER_UID/bus"

        DESKTOP_DIR=""
        if command -v xdg-user-dir >/dev/null 2>&1; then
            DESKTOP_DIR=$(su -s /bin/sh "$REAL_USER" -c 'xdg-user-dir DESKTOP' 2>/dev/null || true)
        fi
        if [ -z "$DESKTOP_DIR" ] || [ ! -d "$DESKTOP_DIR" ]; then
            DESKTOP_DIR="$USER_HOME/Desktop"
        fi
        rm -f "$DESKTOP_DIR/flipper-login.desktop"

        if command -v gnome-extensions >/dev/null 2>&1; then
            su -s /bin/sh "$REAL_USER" -c "DBUS_SESSION_BUS_ADDRESS='$DBUS_ADDR' gnome-extensions disable '${EXT_UUID}'" >/dev/null 2>&1 || true
        fi
    fi
fi

exit 0
EOF
chmod 755 "${DEB_DIR}/DEBIAN/prerm"

cat <<'EOF' > "${DEB_DIR}/DEBIAN/postrm"
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor >/dev/null 2>&1 || true
fi
exit 0
EOF
chmod 755 "${DEB_DIR}/DEBIAN/postrm"

install -Dm755 flipper_login.py "${DEB_DIR}/usr/lib/${APP_NAME}/flipper_login.py"
mkdir -p "${DEB_DIR}/usr/lib/${APP_NAME}/flipper_login"
for f in flipper_login/*.py; do
    install -Dm644 "$f" "${DEB_DIR}/usr/lib/${APP_NAME}/$f"
done
chmod 755 "${DEB_DIR}/usr/lib/${APP_NAME}/flipper_login/helper.py"
chmod 755 "${DEB_DIR}/usr/lib/${APP_NAME}/flipper_login/unplug_lock.py"
install -Dm644 assets/flipper-login.svg "${DEB_DIR}/usr/lib/${APP_NAME}/assets/flipper-login.svg"

# Bundle GNOME Shell Extension system-wide with compiled GSettings schema
if [ -d "${EXT_SRC}" ]; then
    cp -r "${EXT_SRC}/." "${DEB_DIR}/usr/share/gnome-shell/extensions/${EXT_UUID}/"
    if command -v glib-compile-schemas >/dev/null 2>&1; then
        glib-compile-schemas "${DEB_DIR}/usr/share/gnome-shell/extensions/${EXT_UUID}/schemas"
    fi
    find "${DEB_DIR}/usr/share/gnome-shell/extensions/${EXT_UUID}" -type d -exec chmod 755 {} +
    find "${DEB_DIR}/usr/share/gnome-shell/extensions/${EXT_UUID}" -type f -exec chmod 644 {} +
fi

cat <<'EOF' > "${DEB_DIR}/usr/bin/flipper-login"
#!/bin/sh
exec python3 /usr/lib/flipper-login/flipper_login.py "$@"
EOF
chmod 755 "${DEB_DIR}/usr/bin/flipper-login"

cat <<'EOF' > "${DEB_DIR}/usr/bin/flipper-login-restore"
#!/bin/sh
exec python3 /usr/lib/flipper-login/flipper_login/helper.py restore-all "$@"
EOF
chmod 755 "${DEB_DIR}/usr/bin/flipper-login-restore"

install -Dm644 flipper-login.desktop "${DEB_DIR}/usr/share/applications/flipper-login.desktop"
install -Dm644 icon.png "${DEB_DIR}/usr/share/icons/hicolor/256x256/apps/${APP_NAME}.png"
install -Dm644 icon.svg "${DEB_DIR}/usr/share/icons/hicolor/scalable/apps/${APP_NAME}.svg"
install -Dm644 icon.png "${DEB_DIR}/usr/share/pixmaps/${APP_NAME}.png"

cat <<'EOF' > "${DEB_DIR}/etc/udev/rules.d/70-flipper-u2f.rules"
# Flipper Zero FIDO U2F hidraw access for local desktop users (managed by Flipper Login)
KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0483", ATTRS{idProduct}=="5741", TAG+="uaccess"
EOF
chmod 644 "${DEB_DIR}/etc/udev/rules.d/70-flipper-u2f.rules"
chmod 755 "${DEB_DIR}" "${DEB_DIR}/DEBIAN"
chmod 644 "${DEB_DIR}/DEBIAN/control"

echo "Building .deb package..."
dpkg-deb --root-owner-group --build "${DEB_DIR}" "${APP_NAME}_${VERSION}_all.deb"

echo "Build complete!"
echo "  DEB: ${APP_NAME}_${VERSION}_all.deb"
echo "  AppDir: ${APP_DIR}"
