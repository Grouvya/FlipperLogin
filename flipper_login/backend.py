"""High-level application backend bridging the GTK4 UI, USB detector, pamu2fcfg, and pkexec helper."""

from __future__ import annotations

import getpass
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from . import (
    AUTHFILE_PATH,
    BACKUP_DIR,
    METADATA_PATH,
    PAM_U2F_APPID,
    PAM_U2F_ORIGIN,
    UDEV_RULE_PATH,
    UNPLUG_LOCK_UDEV_RULE_PATH,
)
from .pam_config import (
    PAM_SERVICES,
    AuthMode,
    KeyRecord,
    ServiceState,
    get_primary_device_name,
    inspect_service_state,
    is_unplug_lock_enabled,
    list_backups,
    load_user_keys,
    parse_pamu2fcfg_output,
    polkit_needs_hidraw_dropin,
)
from .usb_monitor import FlipperStatus, detect_flipper

HELPER_SCRIPT = Path(__file__).resolve().parent / "helper.py"


@dataclass
class SystemSnapshot:
    username: str
    has_pamu2fcfg: bool
    has_pam_u2f_module: bool
    has_udev_rule: bool
    has_pkexec: bool
    flipper: FlipperStatus
    keys: List[KeyRecord]
    services: Dict[str, ServiceState]
    active_mode: AuthMode
    lock_on_unplug: bool
    polkit_needs_fix: bool
    primary_device_name: str
    backups: List[dict]

    @property
    def prerequisites_ready(self) -> bool:
        return self.has_pamu2fcfg and self.has_pam_u2f_module


def _find_pam_u2f_module() -> bool:
    candidates = [
        Path("/usr/lib/x86_64-linux-gnu/security/pam_u2f.so"),
        Path("/usr/lib/aarch64-linux-gnu/security/pam_u2f.so"),
        Path("/lib/x86_64-linux-gnu/security/pam_u2f.so"),
        Path("/usr/lib/security/pam_u2f.so"),
        Path("/lib/security/pam_u2f.so"),
    ]
    if any(p.is_file() for p in candidates):
        return True
    for root in (Path("/usr/lib"), Path("/lib")):
        if root.is_dir():
            if any(root.glob("*/security/pam_u2f.so")):
                return True
    return False


class FlipperLoginBackend:
    """Thread-safe service layer used by the GTK4 window and dialogs."""

    def __init__(self, username: Optional[str] = None) -> None:
        self.username = username or getpass.getuser()

    def get_snapshot(self) -> SystemSnapshot:
        services: Dict[str, ServiceState] = {}
        detected_mode: Optional[AuthMode] = None
        for spec in PAM_SERVICES:
            st = inspect_service_state(spec)
            services[spec.service_id] = st
            if st.enabled and st.mode and detected_mode is None:
                detected_mode = st.mode

        keys = load_user_keys(
            self.username,
            authfile_path=Path(AUTHFILE_PATH),
            metadata_path=Path(METADATA_PATH),
        )
        flipper = detect_flipper()
        primary_name = (
            keys[0].label
            if keys
            else (
                flipper.display_name
                if flipper.product or flipper.serial
                else get_primary_device_name(self.username)
            )
        )

        return SystemSnapshot(
            username=self.username,
            has_pamu2fcfg=shutil.which("pamu2fcfg") is not None,
            has_pam_u2f_module=_find_pam_u2f_module(),
            has_udev_rule=Path(UDEV_RULE_PATH).is_file(),
            has_pkexec=shutil.which("pkexec") is not None,
            flipper=flipper,
            keys=keys,
            services=services,
            active_mode=detected_mode or AuthMode.STANDALONE,
            lock_on_unplug=is_unplug_lock_enabled(Path(UNPLUG_LOCK_UDEV_RULE_PATH)),
            polkit_needs_fix=polkit_needs_hidraw_dropin(
                bool(services.get("polkit-1") and services["polkit-1"].enabled)
            ),
            primary_device_name=primary_name,
            backups=list_backups(Path(BACKUP_DIR)),
        )

    def _run_helper(self, helper_args: List[str], timeout: int = 120) -> dict:
        if os.environ.get("SNAP_NAME") == "flipper-login" and shutil.which("pkexec") is None:
            raise RuntimeError(
                "Snap strict confinement cannot run pkexec to modify /etc/pam.d directly. "
                "Install the native .deb package from GitHub Releases for one-click PAM configuration, "
                "or run the privileged helper from a host terminal."
            )
        cmd = ["pkexec", sys.executable, str(HELPER_SCRIPT), *helper_args]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        stdout = proc.stdout.strip()
        stderr = proc.stderr.strip()

        if stdout:
            last_line = stdout.splitlines()[-1]
            try:
                data = json.loads(last_line)
                if proc.returncode != 0 and not data.get("ok"):
                    raise RuntimeError(data.get("error") or stderr or "Privileged operation failed.")
                return data
            except json.JSONDecodeError:
                pass

        if proc.returncode in (126, 127):
            raise PermissionError("Administrator authentication was cancelled.")
        raise RuntimeError(stderr or stdout or f"Helper exited with code {proc.returncode}.")

    def install_prerequisites(self) -> dict:
        return self._run_helper(["install-deps"], timeout=240)

    def install_udev_rule(self) -> dict:
        return self._run_helper(["install-udev"], timeout=30)

    def register_flipper_key(self, label: str) -> dict:
        """Register the currently connected Flipper Zero U2F key."""
        flipper = detect_flipper()
        if not flipper.is_u2f_ready:
            raise RuntimeError(
                "Flipper Zero is not in U2F mode. Open Apps → USB → U2F on your Flipper Zero first."
            )

        if flipper.hidraw_accessible:
            proc = subprocess.run(
                [
                    "pamu2fcfg",
                    "-u",
                    self.username,
                    "-o",
                    PAM_U2F_ORIGIN,
                    "-i",
                    PAM_U2F_APPID,
                ],
                capture_output=True,
                text=True,
                timeout=45,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                token = parse_pamu2fcfg_output(proc.stdout, expected_user=self.username)
                return self._run_helper(
                    [
                        "add-key",
                        "--user",
                        self.username,
                        "--token",
                        token,
                        "--label",
                        label,
                    ],
                    timeout=60,
                )

            err_text = (proc.stderr or proc.stdout).strip()
            if "permission" not in err_text.lower() and "no device" not in err_text.lower():
                raise RuntimeError(
                    err_text
                    or "Registration timed out or was cancelled on the Flipper Zero."
                )

        return self._run_helper(
            [
                "register-key",
                "--user",
                self.username,
                "--label",
                label,
            ],
            timeout=90,
        )

    def remove_key(self, key_id: str) -> dict:
        return self._run_helper(
            ["remove-key", "--user", self.username, "--key-id", key_id],
            timeout=60,
        )

    def apply_pam_settings(
        self,
        services: Dict[str, bool],
        mode: AuthMode,
        device_name: str = "Flipper Zero",
        lock_on_unplug: bool = False,
    ) -> dict:
        args = [
            "apply-pam",
            "--mode",
            mode.value,
            "--services-json",
            json.dumps(services),
            "--device-name",
            device_name,
        ]
        if lock_on_unplug:
            args.append("--lock-on-unplug")
        return self._run_helper(args, timeout=60)

    def restore_all(self) -> dict:
        return self._run_helper(["restore-all"], timeout=60)

    def test_authentication(self) -> dict:
        return self._run_helper(["test-auth", "--user", self.username], timeout=60)

    def emergency_restore_command(self) -> str:
        return f"sudo python3 {HELPER_SCRIPT} restore-all"

    def fix_polkit_command(self) -> str:
        return f"sudo python3 {HELPER_SCRIPT} fix-polkit"
