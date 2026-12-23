"""Flipper Login — Standalone & Passwordless Ubuntu authentication using Flipper Zero U2F + PAM."""

import os

__version__ = "1.1.1"

APP_ID = os.environ.get("FLATPAK_ID", "io.github.grouvya.FlipperLogin")
APP_NAME = "Flipper Login"

# System paths managed by the privileged helper
CONFIG_DIR = "/etc/flipper-login"
AUTHFILE_PATH = "/etc/flipper-login/u2f_keys"
METADATA_PATH = "/etc/flipper-login/metadata.json"
BACKUP_DIR = "/var/backups/flipper-login"
UDEV_RULE_PATH = "/etc/udev/rules.d/70-flipper-u2f.rules"
UNPLUG_LOCK_UDEV_RULE_PATH = "/etc/udev/rules.d/71-flipper-lock-on-unplug.rules"
POLKIT_HELPER_UNIT_PATH = "/usr/lib/systemd/system/polkit-agent-helper@.service"
POLKIT_HELPER_DROPIN_PATH = (
    "/etc/systemd/system/polkit-agent-helper@.service.d/flipper-login.conf"
)

# Fixed PAM U2F origin/appid so host renames never invalidate registered keys
PAM_U2F_ORIGIN = "pam://flipper-login"
PAM_U2F_APPID = "pam://flipper-login"
PAM_U2F_CUE_PROMPT = "Press OK on your Flipper Zero..."
