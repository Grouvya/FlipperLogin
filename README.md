<p align="center">
  <img src="screenshots/snapcraft-banner.png" alt="Flipper Login Banner" width="100%" />
</p>

<h1 align="center">Flipper Login</h1>

<p align="center">
  Log in to <strong>Ubuntu</strong> by pressing <strong>OK</strong> on your <strong>Flipper Zero</strong> instead of typing your password.<br />
  Powered by Flipper Zero's built-in <strong>FIDO U2F</strong> app, Linux <strong>PAM (<code>pam_u2f</code>)</strong>, and a native <strong>GTK4 + Libadwaita</strong> desktop interface.
</p>

<p align="center">
  <a href="https://snapcraft.io/flipper-login"><img src="https://snapcraft.io/flipper-login/badge.svg" alt="Get it from the Snap Store" /></a>
  <a href="https://github.com/Grouvya/FlipperLogin/releases"><img src="https://img.shields.io/badge/Ubuntu-.deb%20Package-E95420.svg" alt="Ubuntu .deb Package" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="MIT License" /></a>
  <img src="https://img.shields.io/badge/UI-GTK4%20%2B%20Libadwaita-4a86cf.svg" alt="GTK4 + Libadwaita" />
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776ab.svg" alt="Python 3.10+" />
</p>

---

## Screenshots

| Dark Mode (U2F Ready) | Light Mode (Normal USB Guidance) |
| :---: | :---: |
| ![Dark Mode](screenshots/01-main-dark.png) | ![Light Mode](screenshots/02-main-light.png) |

| Guided Registration Wizard | Live Cryptographic PAM Test |
| :---: | :---: |
| ![Register Dialog](screenshots/03-register-dialog.png) | ![Live PAM Test](screenshots/04-test-auth-dialog.png) |

---

## Features

### Native Ubuntu Experience
- **No Custom Flipper Firmware Needed**: Works out of the box with stock Flipper Zero firmware using its built-in **Apps → USB → U2F** application.
- **Live Flipper Zero USB Detection**: Automatically detects whether your Flipper Zero is disconnected, connected in normal USB mode (with inline `Apps → USB → U2F` guidance), or ready in FIDO U2F HID mode.
- **GTK4 + Libadwaita Design**: Crisp native Wayland/HiDPI rendering with **System / Light / Dark** appearance switching.
- **One-Click Setup**: Installs Ubuntu's official `libpam-u2f` and `pamu2fcfg` packages plus the Flipper Zero USB `uaccess` udev rule through an auditable `pkexec` helper (the GUI never runs as root).

### Flexible & Cryptographically Secure Login
- **Real FIDO U2F Cryptography**: Uses challenge-response ECDSA signatures (`pam_u2f`). Only public keys are stored in `/etc/flipper-login/u2f_keys`; your private key never leaves your Flipper Zero.
- **Standalone Flipper-Only Mode (Default — No Password Fallback)**: Makes your Flipper Zero the exclusive unlock key! If your Flipper Zero is unplugged, Ubuntu will **not** return to a password prompt — instead, it asks: `Plug in <Your Flipper Name> to unlock (open Apps -> USB -> U2F, then press Enter)`.
- **Lock Screen on Unplug**: Optional udev hook that automatically locks Ubuntu 2.5 seconds after unplugging your Flipper Zero (debounced so switching between Normal USB and U2F mode never false-locks).
- **Optional Password Fallback (`sufficient`) & Two-Factor (`required`) Modes**: Switch modes anytime from the Authentication Mode dropdown.
- **Per-Service Toggles**:
  - **Desktop Login & Lock Screen (GDM)** *(Recommended)*
  - **Terminal `sudo` Commands**
  - **GUI Admin Prompts (`polkit-1`)** *(including Ubuntu 26.04 `/usr/lib/pam.d/polkit-1`)*
  - **Console / TTY Login (`login`)** *(keep OFF for `Ctrl+Alt+F3` emergency recovery)*
- **Multiple Backup Keys**: Register multiple Flipper Zeros or backup FIDO U2F keys for the same Ubuntu account.

### Lockout Protection & Recovery
- **Built-In Live PAM Verification**: Cryptographically tests `pam_u2f.so` via `libpam.so.0` before you ever lock your screen.
- **Automatic Backups & Atomic Writes**: Every modified `/etc/pam.d/*` file is backed up to `/var/backups/flipper-login/` before editing, with permanent `.original` snapshots and strict `@include common-auth` validation.
- **Multi-User Safe (`nouserok`)**: Other Ubuntu user accounts without a registered Flipper Zero are completely unaffected.
- **One-Click Restore**: Revert all Ubuntu PAM changes from the UI or via `sudo flipper-login-restore` from any TTY.

---

## Installation

### Method 1: Ubuntu `.deb` Package (Recommended)
Download the latest `flipper-login_1.2.2_all.deb` from [GitHub Releases](https://github.com/Grouvya/FlipperLogin/releases) and install it with `apt` (automatically installs `libpam-u2f`, `pamu2fcfg`, the Flipper Zero udev rule, App Menu + Desktop shortcuts, and **automatically installs & enables the GNOME Shell extension** when GNOME is detected):

```bash
sudo apt install ./flipper-login_1.2.2_all.deb
```

### Method 2: Snap Store
```bash
sudo snap install flipper-login
sudo snap connect flipper-login:hardware-observe
sudo snap connect flipper-login:u2f-devices
```

> **Note on Snap confinement:** Because strict Snap confinement prevents modifying host `/etc/pam.d` files via `pkexec`, install the native `.deb` package above for one-click PAM configuration.

### Method 3: Run from Source
Install GTK4, Libadwaita, and PAM U2F packages:

```bash
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 libpam-u2f pamu2fcfg
```

Clone and launch:

```bash
git clone https://github.com/Grouvya/FlipperLogin.git
cd FlipperLogin
chmod +x flipper_login.py
./flipper_login.py
```

Or add it to your Ubuntu application menu:

```bash
./scripts/install.sh
```

### Method 4: Build `.deb` or `.snap` Locally
```bash
# Build native .deb package
./build_linux.sh
sudo apt install ./flipper-login_1.2.2_all.deb

# Build .snap package
snapcraft pack
sudo snap install --dangerous ./flipper-login_1.2.2_amd64.snap

# Build Flatpak locally (manifest & AppStream metainfo in flatpak/)
flatpak-builder --user --install --force-clean build-dir flatpak/io.github.grouvya.FlipperLogin.yml
```

> **Note on Flatpak:** Because Flipper Login configures host `/etc/pam.d` and `/etc/udev/rules.d` via `pkexec`, the native Ubuntu `.deb` package is strongly recommended over Flatpak or Snap.

---

## GNOME Shell Extension (GNOME 46–50)

Flipper Login includes a full-featured **GNOME Shell top-bar extension** (`flipper-login@grouvya.github.io`) with complete app parity and real-time bidirectional settings sync:
- **Live Top-Bar Indicator**: Green **U2F Ready**, Orange **Open U2F**, Gray **Disconnected** (plus optional status text)
- **Full PAM Control**: Switch between **Flipper Only (Standalone)**, **Password Fallback**, and **Two-Factor (2FA)** modes and toggle **GDM**, **`sudo`**, **Polkit**, and **TTY** right from the top bar
- **Key Management & Testing**: Register new Flipper Zero keys, remove keys (with 2-click confirmation), and run live cryptographic **PAM Test** directly from the menu
- **Lock Controls & Recovery**: Toggle **Lock on Unplug** (both System udev and GNOME Session), **Lock Screen Now**, **Install U2F Support**, **Copy Polkit Fix**, **Copy Recovery Command**, and **Restore Default Ubuntu Login**
- **Real-Time Bidirectional Sync**: Theme, top-bar visibility, notifications, unplug auto-lock, polling interval, PAM services, and keys stay live-synchronized between the desktop app and GNOME extension via `~/.config/flipper-login/settings.json` + GSettings

Install it locally:
```bash
./gnome-extension/install-extension.sh
```

Or pack an `.shell-extension.zip` bundle for GNOME Extensions (extensions.gnome.org):
```bash
./gnome-extension/pack-extension.sh
```

> **Wayland note:** After first install on GNOME Wayland, log out and back in once so GNOME Shell discovers the new extension, then enable it with `gnome-extensions enable flipper-login@grouvya.github.io`.

---

## How to Use

1. Launch **Flipper Login** from your Ubuntu application menu or run `flipper-login`.
2. If prompted, click **Install Now** to install `libpam-u2f`, `pamu2fcfg`, and the Flipper Zero udev rule.
3. Plug in your Flipper Zero via USB-C and open **Apps → USB → U2F** on the Flipper Zero.
4. Wait for the top status badge to turn green (**U2F Ready**), then click **Register Flipper** and press **OK** on your Flipper Zero.
5. Click **Test Login** to confirm `PAM_SUCCESS` before locking your screen.
6. Toggle **Desktop Login & Lock Screen (GDM)** on and click **Apply Changes**.

### Good to Know
- **Password Fallback**: If your Flipper Zero is not plugged in (or U2F is not open), Ubuntu immediately falls back to your normal password prompt.
- **GNOME Login Keyring**: When logging in without typing your password, Ubuntu's GNOME Keyring cannot automatically decrypt your Login keyring with your password, so GNOME may prompt once after login to unlock it.

---

## Emergency Recovery

If you ever want to disable Flipper Login from a terminal or TTY (`Ctrl+Alt+F3`):

```bash
# If installed via .deb
sudo flipper-login-restore

# Or from source
sudo ./scripts/emergency_restore.sh
```

Original PAM backups are always preserved in `/var/backups/flipper-login/`.

---

## Project Structure

```text
FlipperLogin/
├── flipper_login.py              # Executable Adw.Application entry point
├── flipper_login/
│   ├── __init__.py               # Version, App ID, and system path constants
│   ├── usb_monitor.py            # Live sysfs Flipper Zero & FIDO HID detector
│   ├── pam_config.py             # Pure, unit-tested PAM & u2f_keys engine
│   ├── helper.py                 # Scoped privileged CLI helper (invoked via pkexec)
│   ├── backend.py                # High-level orchestration and system snapshots
│   ├── styles.py                 # Libadwaita + Flipper orange CSS styling
│   ├── dialogs.py                # Registration wizard, Live PAM Test, PAM Inspector
│   └── window.py                 # Main GTK4 + Libadwaita window
├── assets/                       # Vector SVG application icon
├── flatpak/                      # Flatpak manifest & AppStream metainfo
├── gnome-extension/              # Companion GNOME Shell 46–50 top-bar extension
├── screenshots/                  # App screenshots and Snap Store banner
├── scripts/                      # Local user installer & emergency recovery script
├── snap/                         # Snapcraft (core24 + gnome) recipe and GUI assets
├── tests/                        # Unit tests for PAM safety and USB detection
└── build_linux.sh                # Native .deb and AppDir packaging script
```

---

## Privacy Policy

**Flipper Login** operates 100% locally on your machine:
- **Zero Telemetry**: No analytics, tracking, or background network calls.
- **Hardware-Backed Keys**: Private keys remain inside your Flipper Zero; only FIDO U2F public key handles are stored locally in `/etc/flipper-login/u2f_keys`.
- **Open Source**: Licensed under the [MIT License](LICENSE).

---

## Support

If you find Flipper Login useful, consider supporting the creator:

**[☕ Support on Revolut](https://revolut.me/grouvya)**

---

<p align="center">Created with ❤️ by <strong>Grouvya</strong></p>
