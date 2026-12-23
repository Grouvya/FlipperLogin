#!/usr/bin/env python3
"""Flipper Login — Passwordless Ubuntu login with Flipper Zero (GTK4 + Libadwaita)."""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

try:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio
except (ImportError, ValueError) as exc:
    sys.stderr.write(
        "Error: GTK4 and Libadwaita Python bindings are required.\n"
        "On Ubuntu: sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1\n"
        f"Details: {exc}\n"
    )
    sys.exit(1)

from flipper_login import APP_ID
from flipper_login.backend import FlipperLoginBackend
from flipper_login.styles import install_css
from flipper_login.window import FlipperLoginWindow


class FlipperLoginApp(Adw.Application):
    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        self._backend = FlipperLoginBackend()

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        install_css()

    def do_activate(self) -> None:
        win = self.props.active_window
        if not win:
            win = FlipperLoginWindow(self, self._backend)
        win.present()


def main() -> int:
    if "--install-extension" in sys.argv[1:]:
        from flipper_login.gnome_ext import install_or_enable_extension

        ok, msg = install_or_enable_extension()
        print(msg)
        return 0 if ok else 1

    app = FlipperLoginApp()
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
