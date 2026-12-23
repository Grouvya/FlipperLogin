#!/usr/bin/env python3
"""Debounced Ubuntu session locker invoked by udev when Flipper Zero is unplugged.

Waits 2.5 seconds before locking so switching Flipper Zero between Normal USB
(0483:5740) and U2F mode (0483:5741) never causes a false screen lock.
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

DEBOUNCE_SECONDS = 2.5


def main() -> int:
    time.sleep(DEBOUNCE_SECONDS)
    status = detect_flipper()
    if status.mode != DeviceMode.DISCONNECTED:
        # Flipper Zero reconnected (e.g. switched between Normal USB and U2F mode)
        return 0

    subprocess.run(["loginctl", "lock-sessions"], check=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
