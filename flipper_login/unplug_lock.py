#!/usr/bin/env python3
"""Debounced Ubuntu session locker invoked by udev when Flipper Zero is unplugged.

Waits 4.5 seconds (polling every 0.5s) before locking so switching Flipper Zero
between Normal USB (0483:5740) and U2F mode (0483:5741) or brief USB re-enumeration
never causes a false screen lock.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

_PACKAGE_PARENT = str(Path(__file__).resolve().parent.parent)
if _PACKAGE_PARENT not in sys.path:
    sys.path.insert(0, _PACKAGE_PARENT)

from flipper_login.usb_monitor import DeviceMode, detect_flipper

DEBOUNCE_SECONDS = 4.5
POLL_STEP_SECONDS = 0.5
STAMP_PATH = Path("/run/flipper-login-unplug.ts")


def _write_stamp(token: str) -> None:
    try:
        STAMP_PATH.write_text(token, encoding="utf-8")
    except OSError:
        pass


def _is_latest_stamp(token: str) -> bool:
    try:
        return STAMP_PATH.read_text(encoding="utf-8").strip() == token
    except OSError:
        return True


def main() -> int:
    token = f"{time.monotonic_ns()}"
    _write_stamp(token)

    deadline = time.monotonic() + DEBOUNCE_SECONDS
    while time.monotonic() < deadline:
        time.sleep(POLL_STEP_SECONDS)
        if not _is_latest_stamp(token):
            # A newer unplug event took over the debounce window
            return 0
        if detect_flipper().mode != DeviceMode.DISCONNECTED:
            # Flipper Zero reconnected (e.g. switched between Normal USB and U2F mode)
            return 0

    if not _is_latest_stamp(token):
        return 0
    if detect_flipper().mode != DeviceMode.DISCONNECTED:
        return 0

    subprocess.run(["loginctl", "lock-sessions"], check=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
