#!/usr/bin/env bash
set -euo pipefail

APP_NAME="flipper-login"
VERSION="1.0.0"
APP_DIR="AppDir"
DEB_DIR="$(mktemp -d /tmp/${APP_NAME}-deb.XXXXXX)"
trap 'rm -rf "${DEB_DIR}"' EXIT

echo "Starting build process for ${APP_NAME} v${VERSION} (GTK4 + Libadwaita)..."

rm -rf "${APP_DIR}" "${APP_NAME}_${VERSION}_all.deb"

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
 Flipper Login is a native GTK4 + Libadwaita desktop application that lets you
 unlock Ubuntu (GDM login screen, lock screen, sudo, Polkit, and TTY) by
 pressing OK on your Flipper Zero's built-in FIDO U2F app instead of typing
 your password, with automatic PAM backups and password fallback.
EOF

cat <<'EOF' > "${DEB_DIR}/DEBIAN/postinst"
#!/bin/sh
set -e
if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload-rules >/dev/null 2>&1 || true
    udevadm trigger --subsystem-match=hidraw >/dev/null 2>&1 || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t /usr/share/icons/hicolor >/dev/null 2>&1 || true
fi
exit 0
EOF
chmod 755 "${DEB_DIR}/DEBIAN/postinst"

cat <<'EOF' > "${DEB_DIR}/DEBIAN/postrm"
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
fi
exit 0
EOF
chmod 755 "${DEB_DIR}/DEBIAN/postrm"

cp flipper_login.py "${DEB_DIR}/usr/lib/${APP_NAME}/"
cp -r flipper_login "${DEB_DIR}/usr/lib/${APP_NAME}/"
cp assets/flipper-login.svg "${DEB_DIR}/usr/lib/${APP_NAME}/assets/"
rm -rf "${DEB_DIR}/usr/lib/${APP_NAME}/flipper_login/__pycache__"
chmod 755 "${DEB_DIR}/usr/lib/${APP_NAME}/flipper_login.py"
chmod 755 "${DEB_DIR}/usr/lib/${APP_NAME}/flipper_login/helper.py"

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

cp flipper-login.desktop "${DEB_DIR}/usr/share/applications/flipper-login.desktop"
cp icon.png "${DEB_DIR}/usr/share/icons/hicolor/256x256/apps/${APP_NAME}.png"
cp icon.svg "${DEB_DIR}/usr/share/icons/hicolor/scalable/apps/${APP_NAME}.svg"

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
