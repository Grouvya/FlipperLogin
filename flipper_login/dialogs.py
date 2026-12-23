"""Interactive GTK4 + Libadwaita dialogs for registration, live testing, and PAM inspection."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from . import (
    AUTHFILE_PATH,
    BACKUP_DIR,
    POLKIT_HELPER_DROPIN_PATH,
    UNPLUG_LOCK_UDEV_RULE_PATH,
)
from .backend import FlipperLoginBackend
from .pam_config import (
    PAM_SERVICES,
    inspect_service_state,
    is_unplug_lock_enabled,
    list_backups,
)
from .usb_monitor import DeviceMode, FlipperStatus, detect_flipper


class RegisterKeyDialog(Adw.Window):
    """Guided wizard dialog to register a Flipper Zero U2F key."""

    def __init__(
        self,
        parent: Gtk.Window,
        backend: FlipperLoginBackend,
        initial_flipper: FlipperStatus,
        on_registered: Callable[[str], None],
    ) -> None:
        super().__init__(
            transient_for=parent,
            modal=True,
            title="Register Flipper Zero",
            default_width=460,
            default_height=420,
            resizable=False,
        )
        self._backend = backend
        self._on_registered = on_registered
        self._busy = False
        self._poll_id: Optional[int] = None

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)

        content = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=16,
            margin_top=18,
            margin_bottom=20,
            margin_start=20,
            margin_end=20,
        )

        # Live Flipper status box inside the dialog
        self._status_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=6,
        )
        self._status_box.add_css_class("flipper-hero-card")

        status_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._status_title = Gtk.Label(xalign=0, hexpand=True)
        self._status_title.add_css_class("heading")
        self._status_pill = Gtk.Label()
        self._status_pill.add_css_class("status-pill")
        status_header.append(self._status_title)
        status_header.append(self._status_pill)

        self._status_desc = Gtk.Label(xalign=0, wrap=True)
        self._status_desc.add_css_class("dim-label")
        self._status_box.append(status_header)
        self._status_box.append(self._status_desc)
        content.append(self._status_box)

        # Label input group
        group = Adw.PreferencesGroup(title="Key Details")
        self._label_row = Adw.EntryRow(title="Device Name")
        default_name = (
            initial_flipper.display_name
            if (
                initial_flipper.mode != DeviceMode.DISCONNECTED
                and initial_flipper.display_name != "U2F Token"
            )
            else "My Flipper Zero"
        )
        self._label_row.set_text(default_name)
        group.add(self._label_row)
        content.append(group)

        # Live registration feedback area
        self._progress_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=12,
            halign=Gtk.Align.CENTER,
            margin_top=4,
        )
        self._spinner = Gtk.Spinner()
        self._progress_label = Gtk.Label(wrap=True)
        self._progress_box.append(self._spinner)
        self._progress_box.append(self._progress_label)
        self._progress_box.set_visible(False)
        content.append(self._progress_box)

        self._error_label = Gtk.Label(xalign=0, wrap=True)
        self._error_label.add_css_class("error")
        self._error_label.set_visible(False)
        content.append(self._error_label)

        # Action buttons
        btn_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=10,
            halign=Gtk.Align.END,
            margin_top=6,
        )
        self._cancel_btn = Gtk.Button(label="Cancel")
        self._cancel_btn.connect("clicked", lambda *_: self.close())

        self._register_btn = Gtk.Button(label="Register Flipper")
        self._register_btn.add_css_class("flipper-accent-btn")
        self._register_btn.add_css_class("pill")
        self._register_btn.connect("clicked", self._on_start_register)

        btn_row.append(self._cancel_btn)
        btn_row.append(self._register_btn)
        content.append(btn_row)

        toolbar.set_content(content)
        self.set_content(toolbar)

        self._update_device_status(initial_flipper)
        self._poll_id = GLib.timeout_add(1000, self._poll_device)
        self.connect("close-request", self._on_close_request)

    def _on_close_request(self, *_args) -> bool:
        if self._busy:
            return True  # Prevent closing mid-registration
        if self._poll_id is not None:
            GLib.source_remove(self._poll_id)
            self._poll_id = None
        return False

    def _poll_device(self) -> bool:
        if not self._busy:
            self._update_device_status(detect_flipper())
        return True

    def _update_device_status(self, flipper: FlipperStatus) -> None:
        for cls in ("flipper-hero-ready", "flipper-hero-normal", "flipper-hero-disconnected"):
            self._status_box.remove_css_class(cls)
        for cls in ("status-pill-ready", "status-pill-normal", "status-pill-offline"):
            self._status_pill.remove_css_class(cls)

        if flipper.is_u2f_ready:
            self._status_box.add_css_class("flipper-hero-ready")
            self._status_pill.add_css_class("status-pill-ready")
            self._status_title.set_text(flipper.display_name)
            self._status_pill.set_text("U2F Ready")
            self._status_desc.set_text(
                "Flipper Zero is in U2F mode! Click 'Register Flipper', then press OK on your Flipper Zero when it vibrates."
            )
            self._register_btn.set_sensitive(not self._busy)
        elif flipper.mode == DeviceMode.NORMAL_USB:
            self._status_box.add_css_class("flipper-hero-normal")
            self._status_pill.add_css_class("status-pill-normal")
            self._status_title.set_text(flipper.display_name)
            self._status_pill.set_text("Open U2F App")
            self._status_desc.set_text(
                "Flipper Zero detected in normal USB mode. On your Flipper Zero, open Apps → USB → U2F."
            )
            self._register_btn.set_sensitive(False)
        else:
            self._status_box.add_css_class("flipper-hero-disconnected")
            self._status_pill.add_css_class("status-pill-offline")
            self._status_title.set_text("Waiting for Flipper Zero")
            self._status_pill.set_text("Disconnected")
            self._status_desc.set_text(
                "Plug in your Flipper Zero via USB-C and open Apps → USB → U2F."
            )
            self._register_btn.set_sensitive(False)

    def _on_start_register(self, *_args) -> None:
        if self._busy:
            return
        label = self._label_row.get_text().strip() or "Flipper Zero"
        self._busy = True
        self._error_label.set_visible(False)
        self._register_btn.set_sensitive(False)
        self._cancel_btn.set_sensitive(False)
        self._label_row.set_sensitive(False)
        self._progress_box.set_visible(True)
        self._spinner.start()
        self._progress_label.set_text(
            "Press the OK button on your Flipper Zero to confirm registration..."
        )

        def worker() -> None:
            try:
                result = self._backend.register_flipper_key(label)
                GLib.idle_add(self._on_register_done, result, None)
            except Exception as exc:
                GLib.idle_add(self._on_register_done, None, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_register_done(self, result: Optional[dict], error: Optional[str]) -> bool:
        self._busy = False
        self._spinner.stop()
        self._progress_box.set_visible(False)
        self._cancel_btn.set_sensitive(True)
        self._label_row.set_sensitive(True)
        self._update_device_status(detect_flipper())

        if error:
            self._error_label.set_text(error)
            self._error_label.set_visible(True)
            return False

        key_label = (result or {}).get("key", {}).get("label", "Flipper Zero")
        if self._poll_id is not None:
            GLib.source_remove(self._poll_id)
            self._poll_id = None
        self.close()
        self._on_registered(key_label)
        return False


class TestAuthDialog(Adw.Window):
    """Live cryptographic PAM authentication test dialog (verifies pam_u2f.so end-to-end)."""

    def __init__(self, parent: Gtk.Window, backend: FlipperLoginBackend) -> None:
        super().__init__(
            transient_for=parent,
            modal=True,
            title="Test Flipper Login",
            default_width=440,
            default_height=310,
            resizable=False,
        )
        self._backend = backend
        self._busy = False

        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())

        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=14,
            margin_top=20,
            margin_bottom=20,
            margin_start=22,
            margin_end=22,
        )

        self._icon = Gtk.Image.new_from_icon_name("security-high-symbolic")
        self._icon.set_pixel_size(48)
        box.append(self._icon)

        self._headline = Gtk.Label(label="Verify Flipper Zero PAM Login", wrap=True)
        self._headline.add_css_class("title-2")
        box.append(self._headline)

        self._body = Gtk.Label(
            label=(
                "This runs a real PAM authentication check using pam_u2f.so against "
                "your registered Flipper Zero keys — without modifying your login screen."
            ),
            wrap=True,
            justify=Gtk.Justification.CENTER,
        )
        self._body.add_css_class("dim-label")
        box.append(self._body)

        self._spinner = Gtk.Spinner()
        self._spinner.set_visible(False)
        box.append(self._spinner)

        btn_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=10,
            halign=Gtk.Align.CENTER,
            margin_top=8,
        )
        self._close_btn = Gtk.Button(label="Close")
        self._close_btn.connect("clicked", lambda *_: self.close())

        self._run_btn = Gtk.Button(label="Start Live Test")
        self._run_btn.add_css_class("flipper-accent-btn")
        self._run_btn.add_css_class("pill")
        self._run_btn.connect("clicked", self._on_run_test)

        btn_row.append(self._close_btn)
        btn_row.append(self._run_btn)
        box.append(btn_row)

        toolbar.set_content(box)
        self.set_content(toolbar)

    def _on_run_test(self, *_args) -> None:
        if self._busy:
            return
        flipper = detect_flipper()
        if not flipper.is_u2f_ready:
            self._headline.set_text("Open U2F App First")
            self._body.set_text(
                "Make sure your Flipper Zero is plugged in and Apps → USB → U2F is open, then try again."
            )
            return

        self._busy = True
        self._run_btn.set_sensitive(False)
        self._close_btn.set_sensitive(False)
        self._spinner.set_visible(True)
        self._spinner.start()
        self._headline.set_text("Press OK on your Flipper Zero...")
        self._body.set_text(
            "Approve the admin prompt first if asked, then press the OK button on your Flipper Zero."
        )

        def worker() -> None:
            try:
                res = self._backend.test_authentication()
                GLib.idle_add(self._on_test_done, res, None)
            except Exception as exc:
                GLib.idle_add(self._on_test_done, None, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_test_done(self, result: Optional[dict], error: Optional[str]) -> bool:
        self._busy = False
        self._spinner.stop()
        self._spinner.set_visible(False)
        self._run_btn.set_sensitive(True)
        self._close_btn.set_sensitive(True)

        if error:
            self._icon.set_from_icon_name("dialog-error-symbolic")
            self._headline.set_text("Test Could Not Run")
            self._body.set_text(error)
            return False

        if result and result.get("ok"):
            self._icon.set_from_icon_name("emblem-ok-symbolic")
            self._headline.set_text("Authentication Succeeded!")
            self._body.set_text(
                "PAM verified your Flipper Zero cryptographically (PAM_SUCCESS). "
                "You are ready to unlock Ubuntu with your Flipper Zero."
            )
        else:
            detail = (result or {}).get("detail", "Authentication failed")
            code = (result or {}).get("pam_code", "?")
            self._icon.set_from_icon_name("dialog-warning-symbolic")
            self._headline.set_text("Authentication Failed")
            self._body.set_text(
                f"PAM returned code {code}: {detail}.\n"
                "Check that the Flipper U2F app is open and this Flipper is registered."
            )
        return False


class PamInspectorDialog(Adw.Window):
    """Read-only diagnostic viewer showing active PAM configuration, authfile, and backups."""

    def __init__(self, parent: Gtk.Window, backend: FlipperLoginBackend) -> None:
        super().__init__(
            transient_for=parent,
            modal=True,
            title="PAM Configuration & Backups",
            default_width=640,
            default_height=500,
        )
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())

        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        clamp = Adw.Clamp(
            maximum_size=620,
            margin_top=16,
            margin_bottom=20,
            margin_start=16,
            margin_end=16,
        )
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

        # Build diagnostic text
        lines = [
            f"Authfile:       {AUTHFILE_PATH}",
            f"Exists:         {'Yes' if Path(AUTHFILE_PATH).is_file() else 'No'}",
            f"Unplug Lock:    {'ENABLED' if is_unplug_lock_enabled(Path(UNPLUG_LOCK_UDEV_RULE_PATH)) else 'disabled'}",
            f"Polkit Drop-in: {'INSTALLED' if Path(POLKIT_HELPER_DROPIN_PATH).is_file() else 'not installed'}",
            f"Backups:        {BACKUP_DIR}",
            f"Recovery:       {backend.emergency_restore_command()}",
            "",
            "=== Managed PAM Services ===",
        ]
        for spec in PAM_SERVICES:
            st = inspect_service_state(spec)
            status = (
                f"ENABLED ({st.mode.value})"
                if st.enabled and st.mode
                else ("disabled" if st.available else "not present")
            )
            lines.append(f"- {spec.service_id}: {status}  [{st.active_path or 'n/a'}]")

        backups = list_backups(Path(BACKUP_DIR))
        lines.append("")
        lines.append(f"=== Backups ({len(backups)}) ===")
        if backups:
            for b in backups[:15]:
                lines.append(f"- {b['name']}  ({b['mtime']}, {b['size']} bytes)")
        else:
            lines.append("(No backups created yet — backups are created automatically before any PAM edit.)")

        text_view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        text_view.get_buffer().set_text("\n".join(lines))
        text_view.set_top_margin(12)
        text_view.set_bottom_margin(12)
        text_view.set_left_margin(12)
        text_view.set_right_margin(12)

        frame = Gtk.Frame()
        frame.set_child(text_view)
        body.append(frame)

        clamp.set_child(body)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)
        self.set_content(toolbar)
