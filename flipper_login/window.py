"""Main GTK4 + Libadwaita application window for Flipper Login."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Dict, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import APP_NAME, __version__
from .backend import FlipperLoginBackend, SystemSnapshot
from .dialogs import PamInspectorDialog, RegisterKeyDialog, TestAuthDialog
from .gnome_ext import (
    get_extension_status,
    install_or_enable_extension,
    snap_host_install_command,
)
from .pam_config import (
    PAM_SERVICES,
    AuthMode,
    KeyRecord,
    format_unplug_prompt,
)
from .usb_monitor import DeviceMode, FlipperStatus
from .user_settings import (
    UserSettings,
    load_user_settings,
    open_extension_gsettings,
    read_gsettings,
    save_user_settings,
    settings_mtime_ns,
)

MODE_ORDER = (AuthMode.STANDALONE, AuthMode.SUFFICIENT, AuthMode.REQUIRED)

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"


class FlipperLoginWindow(Adw.ApplicationWindow):
    """Primary desktop window for configuring passwordless Flipper Zero Ubuntu login."""

    def __init__(self, app: Adw.Application, backend: FlipperLoginBackend) -> None:
        super().__init__(
            application=app,
            title=APP_NAME,
            default_width=700,
            default_height=760,
        )
        self.set_size_request(520, 580)
        self._backend = backend
        self._snapshot: Optional[SystemSnapshot] = None
        self._busy = False
        self._updating_ui = False

        # Pending PAM form state so toggling multiple switches only needs ONE pkexec prompt
        self._pending_services: Dict[str, bool] = {}
        self._pending_mode: AuthMode = AuthMode.STANDALONE
        self._pending_lock_on_unplug: bool = False
        self._service_rows: Dict[str, Adw.SwitchRow] = {}
        self._key_rows: list[Gtk.Widget] = []
        self._gsettings = open_extension_gsettings()
        self._gsettings_handler_id: int = 0
        self._sys_monitors: list[Gio.FileMonitor] = []
        self._user_settings: UserSettings = load_user_settings(gsettings=self._gsettings)
        self._last_settings_mtime: int = settings_mtime_ns()
        self._last_sys_signature: Optional[tuple] = None
        self._poll_id: int = 0

        self._build_ui()
        self._apply_theme_choice(self._user_settings.theme, persist=False)
        self._render_user_settings()
        self._refresh_full()
        self._connect_live_monitors()
        self._restart_poll_timer()
        self.connect("close-request", self._on_close)

    def _on_close(self, *_args) -> bool:
        if self._poll_id:
            GLib.source_remove(self._poll_id)
            self._poll_id = 0
        if self._gsettings is not None and self._gsettings_handler_id:
            self._gsettings.disconnect(self._gsettings_handler_id)
            self._gsettings_handler_id = 0
        for mon in self._sys_monitors:
            mon.cancel()
        self._sys_monitors.clear()
        return False

    # ── UI Construction ────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        self._toast_overlay = Adw.ToastOverlay()
        toolbar_view = Adw.ToolbarView()

        # Header Bar
        header = Adw.HeaderBar()
        refresh_btn = Gtk.Button(
            icon_name="view-refresh-symbolic",
            tooltip_text="Refresh status",
        )
        refresh_btn.connect("clicked", lambda *_: self._refresh_full())
        header.pack_start(refresh_btn)

        menu = Gio.Menu()
        theme_section = Gio.Menu()
        theme_section.append("System Theme", "win.theme::system")
        theme_section.append("Light Theme", "win.theme::light")
        theme_section.append("Dark Theme", "win.theme::dark")
        menu.append_section("Appearance", theme_section)

        tools_section = Gio.Menu()
        tools_section.append("PAM Config & Backups", "win.inspect-pam")
        tools_section.append("Copy Emergency Recovery Command", "win.copy-recovery")
        tools_section.append("About Flipper Login", "win.about")
        menu.append_section(None, tools_section)

        menu_btn = Gtk.MenuButton(
            icon_name="open-menu-symbolic",
            menu_model=menu,
            tooltip_text="Menu",
        )
        header.pack_end(menu_btn)
        toolbar_view.add_top_bar(header)

        # Window actions
        self._add_action("inspect-pam", self._on_inspect_pam)
        self._add_action("copy-recovery", self._on_copy_recovery)
        self._add_action("about", self._on_about)
        self._theme_action = Gio.SimpleAction.new_stateful(
            "theme",
            GLib.VariantType.new("s"),
            GLib.Variant.new_string(self._user_settings.theme),
        )
        self._theme_action.connect("activate", self._on_theme_selected)
        self.add_action(self._theme_action)

        # Scrollable main content
        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        clamp = Adw.Clamp(
            maximum_size=640,
            tightening_threshold=480,
            margin_top=20,
            margin_bottom=28,
            margin_start=18,
            margin_end=18,
        )
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)

        main_box.append(self._build_hero_card())
        main_box.append(self._build_prereq_banner())
        main_box.append(self._build_polkit_fix_banner())
        main_box.append(self._build_keys_group())
        main_box.append(self._build_services_group())
        main_box.append(self._build_extension_sync_group())
        main_box.append(self._build_safety_group())

        clamp.set_child(main_box)
        scroll.set_child(clamp)
        toolbar_view.set_content(scroll)

        # Bottom Apply / Discard bar (slides in when PAM settings have unsaved edits)
        self._apply_revealer = Gtk.Revealer(
            transition_type=Gtk.RevealerTransitionType.SLIDE_UP,
            reveal_child=False,
        )
        apply_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        apply_bar.add_css_class("apply-bar")

        self._apply_label = Gtk.Label(
            label="You have unsaved Ubuntu login changes.",
            xalign=0,
            hexpand=True,
        )
        self._apply_label.add_css_class("heading")

        discard_btn = Gtk.Button(label="Discard")
        discard_btn.connect("clicked", self._on_discard_changes)

        self._apply_btn = Gtk.Button(label="Apply Changes")
        self._apply_btn.add_css_class("flipper-accent-btn")
        self._apply_btn.add_css_class("pill")
        self._apply_btn.connect("clicked", self._on_apply_changes)

        apply_bar.append(self._apply_label)
        apply_bar.append(discard_btn)
        apply_bar.append(self._apply_btn)
        self._apply_revealer.set_child(apply_bar)
        toolbar_view.add_bottom_bar(self._apply_revealer)

        self._toast_overlay.set_child(toolbar_view)
        self.set_content(self._toast_overlay)

    def _add_action(self, name: str, callback) -> None:
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", callback)
        self.add_action(action)

    def _build_hero_card(self) -> Gtk.Widget:
        self._hero_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self._hero_card.add_css_class("flipper-hero-card")

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)

        icon_box = Gtk.Box(valign=Gtk.Align.CENTER)
        icon_box.add_css_class("device-icon-badge")
        svg_path = ASSETS_DIR / "flipper-login.svg"
        if svg_path.is_file():
            img = Gtk.Image.new_from_file(str(svg_path))
        else:
            img = Gtk.Image.new_from_icon_name("security-high-symbolic")
        img.set_pixel_size(40)
        icon_box.append(img)
        top_row.append(icon_box)

        text_col = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=3,
            hexpand=True,
            valign=Gtk.Align.CENTER,
        )
        title_line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self._hero_title = Gtk.Label(label="Checking Flipper Zero...", xalign=0, hexpand=True)
        self._hero_title.add_css_class("title-3")

        self._hero_pill = Gtk.Label(label="Scanning")
        self._hero_pill.add_css_class("status-pill")
        self._hero_pill.add_css_class("status-pill-offline")

        title_line.append(self._hero_title)
        title_line.append(self._hero_pill)

        self._hero_subtitle = Gtk.Label(label="", xalign=0, wrap=True)
        self._hero_subtitle.add_css_class("dim-label")

        text_col.append(title_line)
        text_col.append(self._hero_subtitle)
        top_row.append(text_col)
        self._hero_card.append(top_row)

        # Instruction breadcrumb shown when Flipper is in Normal USB or Disconnected mode
        self._steps_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=6,
            margin_top=2,
        )
        hint_lbl = Gtk.Label(label="On Flipper Zero:")
        hint_lbl.add_css_class("dim-label")
        self._steps_box.append(hint_lbl)
        for idx, step_text in enumerate(("Apps", "USB", "U2F")):
            if idx > 0:
                arrow = Gtk.Label(label="→")
                arrow.add_css_class("dim-label")
                self._steps_box.append(arrow)
            kbd = Gtk.Label(label=step_text)
            kbd.add_css_class("step-kbd")
            self._steps_box.append(kbd)
        self._hero_card.append(self._steps_box)

        return self._hero_card

    def _build_prereq_banner(self) -> Gtk.Widget:
        self._prereq_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        self._prereq_box.add_css_class("prereq-banner")

        icon = Gtk.Image.new_from_icon_name("system-software-install-symbolic")
        icon.set_pixel_size(28)
        self._prereq_box.append(icon)

        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        title = Gtk.Label(label="Install Ubuntu U2F Support", xalign=0)
        title.add_css_class("heading")
        desc = Gtk.Label(
            label="Installs Ubuntu's official libpam-u2f & pamu2fcfg packages plus the Flipper Zero USB udev rule.",
            xalign=0,
            wrap=True,
        )
        desc.add_css_class("dim-label")
        col.append(title)
        col.append(desc)
        self._prereq_box.append(col)

        self._install_spinner = Gtk.Spinner()
        self._install_spinner.set_visible(False)
        self._prereq_box.append(self._install_spinner)

        self._install_btn = Gtk.Button(label="Install Now", valign=Gtk.Align.CENTER)
        self._install_btn.add_css_class("suggested-action")
        self._install_btn.add_css_class("pill")
        self._install_btn.connect("clicked", self._on_install_prereqs)
        self._prereq_box.append(self._install_btn)

        return self._prereq_box

    def _build_polkit_fix_banner(self) -> Gtk.Widget:
        self._polkit_fix_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        self._polkit_fix_box.add_css_class("prereq-banner")
        self._polkit_fix_box.set_visible(False)

        icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
        icon.set_pixel_size(28)
        self._polkit_fix_box.append(icon)

        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        title = Gtk.Label(label="Polkit Needs USB HID Access", xalign=0)
        title.add_css_class("heading")
        desc = Gtk.Label(
            label=(
                "Ubuntu 26.04 sandboxes polkit-agent-helper (PrivateDevices=yes), blocking Flipper Zero U2F "
                "in GUI admin dialogs. Run the fix command once in a terminal with sudo."
            ),
            xalign=0,
            wrap=True,
        )
        desc.add_css_class("dim-label")
        col.append(title)
        col.append(desc)
        self._polkit_fix_box.append(col)

        copy_btn = Gtk.Button(label="Copy Fix Command", valign=Gtk.Align.CENTER)
        copy_btn.add_css_class("suggested-action")
        copy_btn.add_css_class("pill")
        copy_btn.connect("clicked", self._on_copy_polkit_fix)
        self._polkit_fix_box.append(copy_btn)

        return self._polkit_fix_box

    def _build_keys_group(self) -> Gtk.Widget:
        self._keys_group = Adw.PreferencesGroup(
            title="1. Registered Flipper Zero Keys",
            description="Only public keys are stored on Ubuntu. Your private cryptographic key never leaves the Flipper Zero.",
        )

        header_actions = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
            valign=Gtk.Align.CENTER,
        )

        self._test_btn = Gtk.Button(label="Test Login", valign=Gtk.Align.CENTER)
        self._test_btn.set_tooltip_text("Run a live PAM authentication check with your Flipper Zero")
        self._test_btn.connect("clicked", self._on_test_auth)

        self._add_key_btn = Gtk.Button(label="Register Flipper", valign=Gtk.Align.CENTER)
        self._add_key_btn.add_css_class("flipper-accent-btn")
        self._add_key_btn.connect("clicked", self._on_register_key)

        header_actions.append(self._test_btn)
        header_actions.append(self._add_key_btn)
        self._keys_group.set_header_suffix(header_actions)
        return self._keys_group

    def _build_services_group(self) -> Gtk.Widget:
        self._services_group = Adw.PreferencesGroup(
            title="2. Ubuntu Login Integration",
            description="Choose where pressing OK on your Flipper Zero can sign you in.",
        )

        # Auth mode combo
        mode_model = Gtk.StringList.new(
            [
                "Flipper Only",
                "Password Fallback",
                "Two-Factor (2FA)",
            ]
        )
        self._mode_row = Adw.ComboRow(
            title="Authentication Mode",
            subtitle="Standalone: unplugging asks for your Flipper Zero instead of falling back to password.",
            model=mode_model,
            use_markup=False,
        )
        self._mode_row.connect("notify::selected", self._on_mode_changed)
        self._services_group.add(self._mode_row)

        # Live preview of the exact lock-screen prompt shown when Flipper is unplugged
        self._prompt_preview_row = Adw.ActionRow(
            title="Unplugged Lock Screen Prompt",
            subtitle="",
            use_markup=False,
        )
        self._prompt_preview_row.set_subtitle_lines(2)
        self._prompt_preview_row.add_prefix(
            Gtk.Image.new_from_icon_name("dialog-information-symbolic")
        )
        self._services_group.add(self._prompt_preview_row)

        # Auto-lock on Flipper unplug toggle (System udev rule)
        self._unplug_lock_row = Adw.SwitchRow(
            title="Lock on Unplug (System udev)",
            subtitle="Automatically locks Ubuntu 4.5s after unplugging your Flipper Zero (works system-wide).",
            use_markup=False,
        )
        self._unplug_lock_row.connect("notify::active", self._on_unplug_lock_toggled)
        self._services_group.add(self._unplug_lock_row)

        # Service switches
        for spec in PAM_SERVICES:
            row = Adw.SwitchRow(
                title=spec.title,
                subtitle=spec.description,
                use_markup=False,
            )
            if spec.recommended:
                badge = Gtk.Label(label="Recommended", valign=Gtk.Align.CENTER)
                badge.add_css_class("recommended-pill")
                row.add_prefix(badge)
            row.connect("notify::active", self._on_service_toggled, spec.service_id)
            self._service_rows[spec.service_id] = row
            self._services_group.add(row)

        return self._services_group

    def _build_extension_sync_group(self) -> Gtk.Widget:
        group = Adw.PreferencesGroup(
            title=GLib.markup_escape_text("3. GNOME Extension & Synced Preferences"),
            description="Changes here sync live with the Flipper Login GNOME Shell top-bar extension.",
        )

        # GNOME Shell Extension status & 1-click install/enable row
        self._ext_status_row = Adw.ActionRow(
            title="GNOME Shell Extension",
            subtitle="Checking GNOME Shell availability...",
            use_markup=False,
        )
        self._ext_status_row.add_prefix(
            Gtk.Image.new_from_icon_name("application-x-addon-symbolic")
        )
        self._ext_action_btn = Gtk.Button(label="Install Extension", valign=Gtk.Align.CENTER)
        self._ext_action_btn.add_css_class("suggested-action")
        self._ext_action_btn.connect("clicked", self._on_install_extension_clicked)
        self._ext_status_row.add_suffix(self._ext_action_btn)
        group.add(self._ext_status_row)

        self._ext_show_label_row = Adw.SwitchRow(
            title="Show Top-Bar Status Text",
            subtitle="Display U2F Ready / Open U2F / Offline next to the GNOME top-bar icon.",
            use_markup=False,
        )
        self._ext_show_label_row.connect("notify::active", self._on_user_pref_changed)
        group.add(self._ext_show_label_row)

        self._ext_hide_offline_row = Adw.SwitchRow(
            title="Hide Top-Bar Icon When Disconnected",
            subtitle="Only show the GNOME top-bar indicator while your Flipper Zero is plugged in.",
            use_markup=False,
        )
        self._ext_hide_offline_row.connect("notify::active", self._on_user_pref_changed)
        group.add(self._ext_hide_offline_row)

        self._ext_notify_row = Adw.SwitchRow(
            title="Desktop Notifications",
            subtitle="Notify when your Flipper Zero enters U2F mode or disconnects.",
            use_markup=False,
        )
        self._ext_notify_row.connect("notify::active", self._on_user_pref_changed)
        group.add(self._ext_notify_row)

        self._ext_session_lock_row = Adw.SwitchRow(
            title="Lock Screen on Unplug (GNOME Session)",
            subtitle="Lock the GNOME session directly from the extension 4s after unplugging.",
            use_markup=False,
        )
        self._ext_session_lock_row.connect("notify::active", self._on_user_pref_changed)
        group.add(self._ext_session_lock_row)

        self._ext_poll_row = Adw.SpinRow(
            title="USB Check Interval (Seconds)",
            subtitle="Shared polling interval for both this app and the GNOME extension.",
            adjustment=Gtk.Adjustment(
                lower=1,
                upper=10,
                step_increment=1,
                page_increment=1,
                value=self._user_settings.poll_interval,
            ),
            use_markup=False,
        )
        self._ext_poll_row.connect("notify::value", self._on_user_pref_changed)
        group.add(self._ext_poll_row)

        return group

    def _build_safety_group(self) -> Gtk.Widget:
        group = Adw.PreferencesGroup(
            title=GLib.markup_escape_text("Safety & Recovery"),
            description="Every PAM edit is backed up automatically so you can always revert cleanly.",
        )

        # Helpful info expander
        info_expander = Adw.ExpanderRow(
            title="How Fallback & GNOME Keyring Work",
            subtitle="Important notes before locking your screen",
            use_markup=False,
        )
        info_expander.add_prefix(Gtk.Image.new_from_icon_name("dialog-information-symbolic"))

        tips = [
            (
                "Standalone Flipper-Only Mode (No Password Fallback)",
                "When Flipper Only mode is active, unplugging your Flipper Zero will NOT fall back to password. Ubuntu asks you to plug in your named Flipper Zero and open Apps → USB → U2F to unlock.",
            ),
            (
                "Emergency TTY Recovery",
                "Keep Console / TTY Login turned OFF so you can always press Ctrl+Alt+F3, sign in with your Ubuntu password, and run 'sudo flipper-login-restore' if you ever misplace your Flipper Zero.",
            ),
            (
                "GNOME Login Keyring prompt",
                "When logging in without typing your password, Ubuntu's GNOME Keyring cannot auto-unlock with your password, so GNOME may prompt once after login for your keyring password.",
            ),
            (
                "Multi-user safe",
                "Other Ubuntu accounts without a registered Flipper Zero are completely unaffected and keep using passwords normally.",
            ),
        ]
        for tip_title, tip_body in tips:
            tip_row = Adw.ActionRow(title=tip_title, subtitle=tip_body, use_markup=False)
            tip_row.set_subtitle_lines(3)
            info_expander.add_row(tip_row)
        group.add(info_expander)

        # Inspect PAM & Backups
        inspect_row = Adw.ActionRow(
            title="View PAM Configuration & Backups",
            subtitle="Inspect active rules in /etc/pam.d and saved backups",
            activatable=True,
            use_markup=False,
        )
        inspect_row.add_prefix(Gtk.Image.new_from_icon_name("document-properties-symbolic"))
        inspect_row.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
        inspect_row.connect("activated", self._on_inspect_pam)
        group.add(inspect_row)

        # Emergency restore button
        restore_row = Adw.ActionRow(
            title="Disable & Restore Default Ubuntu Login",
            subtitle="Cleanly removes Flipper Login from all PAM services",
            use_markup=False,
        )
        restore_row.add_prefix(Gtk.Image.new_from_icon_name("edit-undo-symbolic"))
        self._restore_btn = Gtk.Button(label="Restore Defaults", valign=Gtk.Align.CENTER)
        self._restore_btn.add_css_class("destructive-action")
        self._restore_btn.connect("clicked", self._on_restore_all)
        restore_row.add_suffix(self._restore_btn)
        group.add(restore_row)

        return group

    # ── State Sync & Live USB Polling ──────────────────────────────────────

    def _connect_live_monitors(self) -> None:
        # 1. Instant <1ms D-Bus GSettings sync from GNOME Extension / Extension Prefs
        if self._gsettings is not None:
            self._gsettings_handler_id = self._gsettings.connect(
                "changed", self._on_gsettings_changed
            )

        # 2. Live filesystem monitors for PAM, Flipper keys, and udev unplug-lock edits
        for watch_dir in ("/etc/flipper-login", "/etc/pam.d", "/etc/udev/rules.d"):
            p = Path(watch_dir)
            if not p.is_dir():
                continue
            try:
                mon = Gio.File.new_for_path(watch_dir).monitor_directory(
                    Gio.FileMonitorFlags.NONE, None
                )
                mon.connect("changed", self._on_system_files_changed)
                self._sys_monitors.append(mon)
            except Exception:
                pass

    def _on_gsettings_changed(self, gsettings, _key: str) -> None:
        if self._updating_ui:
            return
        old_poll = self._user_settings.poll_interval
        self._user_settings = read_gsettings(gsettings)
        # Mirror to JSON without re-writing GSettings
        save_user_settings(self._user_settings, sync_gsettings=False)
        self._last_settings_mtime = settings_mtime_ns()
        self._apply_theme_choice(self._user_settings.theme, persist=False)
        self._render_user_settings()
        if self._user_settings.poll_interval != old_poll:
            self._restart_poll_timer()

    def _on_system_files_changed(self, _mon, _file, _other, event_type) -> None:
        if event_type not in (
            Gio.FileMonitorEvent.CHANGES_DONE_HINT,
            Gio.FileMonitorEvent.CREATED,
            Gio.FileMonitorEvent.DELETED,
            Gio.FileMonitorEvent.MOVED_IN,
        ):
            return
        if self._busy or self._has_pending_changes():
            return
        GLib.idle_add(self._sync_system_state_if_changed)

    def _sync_system_state_if_changed(self) -> bool:
        if self._busy or self._has_pending_changes():
            return False
        latest = self._backend.get_snapshot()
        sig = self._compute_sys_signature(latest)
        if sig != self._last_sys_signature:
            self._snapshot = latest
            self._last_sys_signature = sig
            self._pending_mode = latest.active_mode
            self._pending_lock_on_unplug = latest.lock_on_unplug
            self._pending_services = {
                sid: st.enabled for sid, st in latest.services.items()
            }
            self._render_all(latest)
        return False

    def _restart_poll_timer(self) -> None:
        if self._poll_id:
            GLib.source_remove(self._poll_id)
            self._poll_id = 0
        interval_ms = max(1000, min(10000, int(self._user_settings.poll_interval) * 1000))
        self._poll_id = GLib.timeout_add(interval_ms, self._poll_usb_status)

    def _compute_sys_signature(self, snap: SystemSnapshot) -> tuple:
        return (
            snap.prerequisites_ready,
            snap.polkit_needs_fix,
            snap.active_mode,
            snap.lock_on_unplug,
            tuple((k.key_id, k.label) for k in snap.keys),
            tuple((sid, st.enabled, st.mode) for sid, st in sorted(snap.services.items())),
        )

    def _render_user_settings(self) -> None:
        self._updating_ui = True
        try:
            s = self._user_settings
            self._ext_show_label_row.set_active(s.show_status_label)
            self._ext_hide_offline_row.set_active(s.hide_when_disconnected)
            self._ext_notify_row.set_active(s.notify_on_change)
            self._ext_session_lock_row.set_active(s.session_unplug_lock)
            self._ext_poll_row.set_value(s.poll_interval)
            self._render_extension_status_row()
        finally:
            self._updating_ui = False

    def _render_extension_status_row(self) -> None:
        ext = get_extension_status()
        if not ext.gnome_available:
            self._ext_status_row.set_subtitle("GNOME Shell was not detected on this system.")
            self._ext_action_btn.set_visible(False)
        elif ext.installed_scope and ext.enabled:
            scope = "system (.deb)" if ext.installed_scope == "system" else "user"
            self._ext_status_row.set_subtitle(
                f"Installed ({scope}) and enabled — synced live with this app."
            )
            self._ext_action_btn.set_visible(False)
        elif ext.installed_scope and not ext.enabled:
            self._ext_status_row.set_subtitle(
                "Extension is installed but currently disabled in GNOME Shell."
            )
            self._ext_action_btn.set_label("Enable Extension")
            self._ext_action_btn.set_visible(True)
        elif ext.in_snap:
            self._ext_status_row.set_subtitle(
                "Bundled inside this Snap. Copy the 1-line command to install it into GNOME Shell."
            )
            self._ext_action_btn.set_label("Copy Install Command")
            self._ext_action_btn.set_visible(True)
        else:
            self._ext_status_row.set_subtitle(
                "GNOME Shell detected! Install the companion top-bar extension with one click."
            )
            self._ext_action_btn.set_label("Install Extension")
            self._ext_action_btn.set_visible(True)

    def _on_install_extension_clicked(self, *_args) -> None:
        ext = get_extension_status()
        if ext.in_snap and not ext.installed_scope:
            cmd = snap_host_install_command()
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(cmd)
            self._show_toast("GNOME extension install command copied! Paste it into Terminal.")
            return

        ok, msg = install_or_enable_extension()
        if ok:
            self._show_toast(msg, timeout=6)
        else:
            self._show_error("GNOME Extension Setup", msg)
        self._render_extension_status_row()

    def _on_user_pref_changed(self, *_args) -> None:
        if self._updating_ui:
            return
        old_poll = self._user_settings.poll_interval
        self._user_settings = save_user_settings(
            UserSettings(
                theme=self._user_settings.theme,
                show_status_label=self._ext_show_label_row.get_active(),
                hide_when_disconnected=self._ext_hide_offline_row.get_active(),
                notify_on_change=self._ext_notify_row.get_active(),
                session_unplug_lock=self._ext_session_lock_row.get_active(),
                poll_interval=int(round(self._ext_poll_row.get_value())),
            ),
            gsettings=self._gsettings,
        )
        self._last_settings_mtime = settings_mtime_ns()
        if self._user_settings.poll_interval != old_poll:
            self._restart_poll_timer()

    def _poll_usb_status(self) -> bool:
        # 1. Pick up shared preference changes (GSettings primary, JSON fallback)
        if self._gsettings is not None:
            gs_latest = read_gsettings(self._gsettings)
            if gs_latest != self._user_settings:
                old_poll = self._user_settings.poll_interval
                self._user_settings = gs_latest
                self._apply_theme_choice(self._user_settings.theme, persist=False)
                self._render_user_settings()
                if self._user_settings.poll_interval != old_poll:
                    self._restart_poll_timer()
        else:
            current_mtime = settings_mtime_ns()
            if current_mtime != self._last_settings_mtime:
                self._last_settings_mtime = current_mtime
                old_poll = self._user_settings.poll_interval
                self._user_settings = load_user_settings(sync_gsettings=False)
                self._apply_theme_choice(self._user_settings.theme, persist=False)
                self._render_user_settings()
                if self._user_settings.poll_interval != old_poll:
                    self._restart_poll_timer()

        # 2. Pick up USB status + external PAM/key edits made from the GNOME Extension
        if self._snapshot is not None:
            if not self._busy and not self._has_pending_changes():
                latest = self._backend.get_snapshot()
                sig = self._compute_sys_signature(latest)
                if sig != self._last_sys_signature:
                    self._snapshot = latest
                    self._last_sys_signature = sig
                    self._pending_mode = latest.active_mode
                    self._pending_lock_on_unplug = latest.lock_on_unplug
                    self._pending_services = {
                        sid: st.enabled for sid, st in latest.services.items()
                    }
                    self._render_all(latest)
                    return True
                self._snapshot.flipper = latest.flipper
                self._render_hero(latest.flipper)
            else:
                from .usb_monitor import detect_flipper

                flipper = detect_flipper()
                self._snapshot.flipper = flipper
                self._render_hero(flipper)
        return True

    def _refresh_full(self) -> None:
        snap = self._backend.get_snapshot()
        self._snapshot = snap
        self._last_sys_signature = self._compute_sys_signature(snap)
        self._pending_mode = snap.active_mode
        self._pending_lock_on_unplug = snap.lock_on_unplug
        self._pending_services = {
            sid: st.enabled for sid, st in snap.services.items()
        }
        self._render_all(snap)

    def _render_all(self, snap: SystemSnapshot) -> None:
        self._updating_ui = True
        try:
            self._render_hero(snap.flipper)
            self._prereq_box.set_visible(not snap.prerequisites_ready)
            self._polkit_fix_box.set_visible(snap.polkit_needs_fix)

            # Keys section
            for row in self._key_rows:
                self._keys_group.remove(row)
            self._key_rows.clear()

            if snap.keys:
                for key in snap.keys:
                    row = self._make_key_row(key)
                    self._keys_group.add(row)
                    self._key_rows.append(row)
            else:
                empty_row = Adw.ActionRow(
                    title="No Flipper Zero Registered Yet",
                    subtitle=f"Account: {snap.username} — Open Apps → USB → U2F on your Flipper Zero and click 'Register Flipper'.",
                    use_markup=False,
                )
                empty_row.add_prefix(Gtk.Image.new_from_icon_name("channel-insecure-symbolic"))
                self._keys_group.add(empty_row)
                self._key_rows.append(empty_row)

            self._add_key_btn.set_sensitive(snap.prerequisites_ready and not self._busy)
            self._test_btn.set_sensitive(
                snap.prerequisites_ready and bool(snap.keys) and not self._busy
            )

            # Services section
            can_configure = snap.prerequisites_ready and bool(snap.keys) and not self._busy
            self._mode_row.set_selected(MODE_ORDER.index(self._pending_mode))
            self._mode_row.set_sensitive(can_configure)
            self._update_mode_descriptions(snap.primary_device_name)

            self._unplug_lock_row.set_active(self._pending_lock_on_unplug)
            self._unplug_lock_row.set_sensitive(can_configure)
            self._unplug_lock_row.set_subtitle(
                f"Automatically locks Ubuntu 4.5s after unplugging {snap.primary_device_name}."
            )

            any_enabled = False
            for spec in PAM_SERVICES:
                st = snap.services[spec.service_id]
                row = self._service_rows[spec.service_id]
                row.set_active(self._pending_services.get(spec.service_id, False))
                if not st.available:
                    row.set_sensitive(False)
                    row.set_subtitle("Not installed on this system.")
                elif not snap.prerequisites_ready:
                    row.set_sensitive(False)
                    row.set_subtitle("Install Ubuntu U2F support above first.")
                elif not snap.keys:
                    row.set_sensitive(False)
                    row.set_subtitle("Register a Flipper Zero key first to enable.")
                else:
                    row.set_sensitive(not self._busy)
                    row.set_subtitle(spec.description)
                if st.enabled:
                    any_enabled = True

            self._restore_btn.set_sensitive(any_enabled and not self._busy)
            self._update_dirty_bar()
        finally:
            self._updating_ui = False

    def _render_hero(self, flipper: FlipperStatus) -> None:
        for cls in ("flipper-hero-ready", "flipper-hero-normal", "flipper-hero-disconnected"):
            self._hero_card.remove_css_class(cls)
        for cls in ("status-pill-ready", "status-pill-normal", "status-pill-offline"):
            self._hero_pill.remove_css_class(cls)

        if flipper.mode == DeviceMode.U2F_READY:
            self._hero_card.add_css_class("flipper-hero-ready")
            self._hero_pill.add_css_class("status-pill-ready")
            self._hero_pill.set_text("U2F Ready")
            friendly_name = (
                flipper.display_name
                if flipper.display_name and flipper.display_name != "U2F Token"
                else (
                    self._snapshot.primary_device_name
                    if self._snapshot and self._snapshot.primary_device_name
                    else "Flipper Zero"
                )
            )
            self._hero_title.set_text(friendly_name)
            detail_parts = ["Connected in U2F Security Key mode"]
            if flipper.hidraw_path:
                detail_parts.append(flipper.hidraw_path)
            if flipper.vendor_id and flipper.product_id:
                detail_parts.append(f"USB {flipper.vendor_id}:{flipper.product_id}")
            self._hero_subtitle.set_text(" · ".join(detail_parts))
            self._steps_box.set_visible(False)

        elif flipper.mode == DeviceMode.OTHER_FIDO_READY:
            self._hero_card.add_css_class("flipper-hero-ready")
            self._hero_pill.add_css_class("status-pill-ready")
            self._hero_pill.set_text("FIDO U2F Ready")
            self._hero_title.set_text(flipper.display_name)
            self._hero_subtitle.set_text(
                f"Compatible FIDO U2F device detected ({flipper.hidraw_path or 'USB HID'})."
            )
            self._steps_box.set_visible(False)

        elif flipper.mode == DeviceMode.NORMAL_USB:
            self._hero_card.add_css_class("flipper-hero-normal")
            self._hero_pill.add_css_class("status-pill-normal")
            self._hero_pill.set_text("Open U2F App")
            self._hero_title.set_text(flipper.display_name)
            self._hero_subtitle.set_text(
                "Flipper Zero is connected over USB. Switch it into U2F mode to register or log in:"
            )
            self._steps_box.set_visible(True)

        elif flipper.mode == DeviceMode.DFU:
            self._hero_card.add_css_class("flipper-hero-normal")
            self._hero_pill.add_css_class("status-pill-normal")
            self._hero_pill.set_text("DFU Mode")
            self._hero_title.set_text("Flipper Zero (DFU Mode)")
            self._hero_subtitle.set_text(
                "Reboot your Flipper Zero normally, then open Apps → USB → U2F."
            )
            self._steps_box.set_visible(True)

        else:
            self._hero_card.add_css_class("flipper-hero-disconnected")
            self._hero_pill.add_css_class("status-pill-offline")
            self._hero_pill.set_text("Not Connected")
            self._hero_title.set_text("Connect Your Flipper Zero")
            self._hero_subtitle.set_text(
                "Plug your Flipper Zero into USB-C and launch its built-in U2F app:"
            )
            self._steps_box.set_visible(True)

    def _make_key_row(self, key: KeyRecord) -> Adw.ActionRow:
        sub_parts = [f"Account: {key.username}", f"ID: {key.key_id}"]
        if key.added_at:
            sub_parts.append(f"Added {key.added_at}")
        row = Adw.ActionRow(
            title=key.label,
            subtitle=" · ".join(sub_parts),
            use_markup=False,
        )
        row.add_prefix(Gtk.Image.new_from_icon_name("dialog-password-symbolic"))

        del_btn = Gtk.Button(
            icon_name="user-trash-symbolic",
            valign=Gtk.Align.CENTER,
            tooltip_text="Remove this Flipper Zero key",
        )
        del_btn.add_css_class("flat")
        del_btn.add_css_class("destructive-action")
        del_btn.connect("clicked", self._on_remove_key_clicked, key)
        row.add_suffix(del_btn)
        return row

    def _update_mode_descriptions(self, device_name: str) -> None:
        if self._pending_mode == AuthMode.STANDALONE:
            self._mode_row.set_subtitle(
                f"Standalone: no password fallback — asks to plug in {device_name} when unplugged."
            )
            self._prompt_preview_row.set_subtitle(format_unplug_prompt(device_name))
            self._prompt_preview_row.set_visible(True)
        elif self._pending_mode == AuthMode.SUFFICIENT:
            self._mode_row.set_subtitle(
                f"Press OK on {device_name} to unlock; falls back to Ubuntu password when unplugged."
            )
            self._prompt_preview_row.set_visible(False)
        else:
            self._mode_row.set_subtitle(
                f"Two-Factor: requires both your Ubuntu password and pressing OK on {device_name}."
            )
            self._prompt_preview_row.set_visible(False)

    def _has_pending_changes(self) -> bool:
        if self._snapshot is None:
            return False
        any_target_enabled = any(self._pending_services.values())
        if any_target_enabled and self._pending_mode != self._snapshot.active_mode:
            if any(st.enabled for st in self._snapshot.services.values()):
                return True
        if self._pending_lock_on_unplug != self._snapshot.lock_on_unplug:
            return True
        for sid, st in self._snapshot.services.items():
            if self._pending_services.get(sid, False) != st.enabled:
                return True
        return False

    def _update_dirty_bar(self) -> None:
        dirty = self._has_pending_changes() and not self._busy
        self._apply_revealer.set_reveal_child(dirty)

    # ── Event Handlers ─────────────────────────────────────────────────────

    def _show_toast(self, message: str, timeout: int = 4) -> None:
        toast = Adw.Toast(title=message, timeout=timeout)
        self._toast_overlay.add_toast(toast)

    def _show_error(self, heading: str, detail: str) -> None:
        dlg = Adw.MessageDialog(
            transient_for=self,
            heading=heading,
            body=detail,
        )
        dlg.add_response("ok", "OK")
        dlg.set_default_response("ok")
        dlg.present()

    def _on_install_prereqs(self, *_args) -> None:
        if self._busy:
            return
        self._busy = True
        self._install_btn.set_sensitive(False)
        self._install_btn.set_label("Installing...")
        self._install_spinner.set_visible(True)
        self._install_spinner.start()

        def worker() -> None:
            try:
                self._backend.install_prerequisites()
                GLib.idle_add(self._on_install_done, None)
            except Exception as exc:
                GLib.idle_add(self._on_install_done, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_install_done(self, error: Optional[str]) -> bool:
        self._busy = False
        self._install_spinner.stop()
        self._install_spinner.set_visible(False)
        self._install_btn.set_sensitive(True)
        self._install_btn.set_label("Install Now")

        if error:
            self._show_error("Could Not Install Prerequisites", error)
        else:
            self._show_toast("Ubuntu U2F support & Flipper udev rule installed!")
        self._refresh_full()
        return False

    def _on_register_key(self, *_args) -> None:
        if self._snapshot is None:
            return
        dlg = RegisterKeyDialog(
            parent=self,
            backend=self._backend,
            initial_flipper=self._snapshot.flipper,
            on_registered=self._on_key_registered,
        )
        dlg.present()

    def _on_key_registered(self, label: str) -> None:
        self._refresh_full()
        self._show_toast(f"Registered '{label}'! Toggle Desktop Login below to enable.")

    def _on_remove_key_clicked(self, _btn, key: KeyRecord) -> None:
        if self._snapshot is None or self._busy:
            return
        is_last = len(self._snapshot.keys) <= 1
        body = f"Remove '{key.label}' ({key.key_id}) from Flipper Login?"
        if is_last:
            body += (
                "\n\nThis is your last registered key, so Flipper Login will also be "
                "disabled on all Ubuntu PAM services automatically."
            )

        dlg = Adw.MessageDialog(
            transient_for=self,
            heading="Remove Flipper Zero Key?",
            body=body,
        )
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("remove", "Remove Key")
        dlg.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.connect("response", self._on_confirm_remove_key, key)
        dlg.present()

    def _on_confirm_remove_key(self, _dlg, response: str, key: KeyRecord) -> None:
        if response != "remove":
            return
        self._busy = True
        self._update_dirty_bar()

        def worker() -> None:
            try:
                res = self._backend.remove_key(key.key_id)
                GLib.idle_add(self._on_remove_key_done, key.label, res, None)
            except Exception as exc:
                GLib.idle_add(self._on_remove_key_done, key.label, None, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_remove_key_done(
        self, label: str, result: Optional[dict], error: Optional[str]
    ) -> bool:
        self._busy = False
        if error:
            self._show_error("Failed to Remove Key", error)
        else:
            auto_disabled = (result or {}).get("auto_disabled_services") or []
            if auto_disabled:
                self._show_toast(
                    f"Removed '{label}' and restored default password login."
                )
            else:
                self._show_toast(f"Removed '{label}'.")
        self._refresh_full()
        return False

    def _on_mode_changed(self, combo: Adw.ComboRow, _pspec) -> None:
        if self._updating_ui:
            return
        idx = combo.get_selected()
        self._pending_mode = MODE_ORDER[idx] if 0 <= idx < len(MODE_ORDER) else AuthMode.STANDALONE
        device_name = self._snapshot.primary_device_name if self._snapshot else "Flipper Zero"
        self._update_mode_descriptions(device_name)
        self._update_dirty_bar()

    def _on_unplug_lock_toggled(self, row: Adw.SwitchRow, _pspec) -> None:
        if self._updating_ui:
            return
        self._pending_lock_on_unplug = row.get_active()
        self._update_dirty_bar()

    def _on_service_toggled(self, row: Adw.SwitchRow, _pspec, service_id: str) -> None:
        if self._updating_ui:
            return
        self._pending_services[service_id] = row.get_active()
        self._update_dirty_bar()

    def _on_discard_changes(self, *_args) -> None:
        self._refresh_full()

    def _on_apply_changes(self, *_args) -> None:
        if self._busy or self._snapshot is None:
            return
        any_enabled = any(
            enabled
            for sid, enabled in self._pending_services.items()
            if self._snapshot.services[sid].available
        )
        # Confirm once when activating Standalone Flipper-Only mode (disables password fallback)
        if (
            any_enabled
            and self._pending_mode == AuthMode.STANDALONE
            and (
                self._snapshot.active_mode != AuthMode.STANDALONE
                or not any(st.enabled for st in self._snapshot.services.values())
            )
        ):
            dev = self._snapshot.primary_device_name
            tty_warn = (
                "\n\nWARNING: Console / TTY Login is also enabled — keep a backup Flipper key registered!"
                if self._pending_services.get("login")
                else "\n\nTip: Console / TTY Login is kept OFF so Ctrl+Alt+F3 emergency recovery remains available."
            )
            dlg = Adw.MessageDialog(
                transient_for=self,
                heading="Enable Standalone Flipper-Only Login?",
                body=(
                    f"Password fallback will be disabled on the enabled Ubuntu services for "
                    f"'{self._snapshot.username}'.\n\n"
                    f"When '{dev}' is unplugged, Ubuntu will ask you to plug in '{dev}' "
                    f"to unlock instead of returning to a password prompt.{tty_warn}"
                ),
            )
            dlg.add_response("cancel", "Cancel")
            dlg.add_response("apply", "Enable Standalone Mode")
            dlg.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)
            dlg.set_default_response("apply")
            dlg.connect("response", self._on_confirm_apply_standalone)
            dlg.present()
            return

        self._commit_pam_changes()

    def _on_confirm_apply_standalone(self, _dlg, response: str) -> None:
        if response == "apply":
            self._commit_pam_changes()

    def _commit_pam_changes(self) -> None:
        if self._busy or self._snapshot is None:
            return
        services_to_apply = {
            sid: enabled
            for sid, enabled in self._pending_services.items()
            if self._snapshot.services[sid].available
        }
        mode = self._pending_mode
        device_name = self._snapshot.primary_device_name
        lock_on_unplug = self._pending_lock_on_unplug
        self._busy = True
        self._apply_btn.set_sensitive(False)
        self._apply_btn.set_label("Applying...")

        def worker() -> None:
            try:
                self._backend.apply_pam_settings(
                    services_to_apply,
                    mode,
                    device_name=device_name,
                    lock_on_unplug=lock_on_unplug,
                )
                GLib.idle_add(self._on_apply_done, None)
            except Exception as exc:
                GLib.idle_add(self._on_apply_done, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_apply_done(self, error: Optional[str]) -> bool:
        self._busy = False
        self._apply_btn.set_sensitive(True)
        self._apply_btn.set_label("Apply Changes")
        if error:
            self._show_error("Could Not Update Ubuntu PAM", error)
        else:
            self._show_toast("Ubuntu login settings applied! Click 'Test Login' to verify.")
        self._refresh_full()
        return False

    def _on_test_auth(self, *_args) -> None:
        dlg = TestAuthDialog(parent=self, backend=self._backend)
        dlg.present()

    def _on_restore_all(self, *_args) -> None:
        dlg = Adw.MessageDialog(
            transient_for=self,
            heading="Restore Default Ubuntu Login?",
            body=(
                "This removes Flipper Zero authentication from all Ubuntu PAM services "
                "(Desktop Login, sudo, Polkit, TTY). Your registered Flipper keys remain saved "
                "in case you want to re-enable it later."
            ),
        )
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("restore", "Restore Defaults")
        dlg.set_response_appearance("restore", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.connect("response", self._on_confirm_restore)
        dlg.present()

    def _on_confirm_restore(self, _dlg, response: str) -> None:
        if response != "restore":
            return
        self._busy = True

        def worker() -> None:
            try:
                res = self._backend.restore_all()
                GLib.idle_add(self._on_restore_done, res, None)
            except Exception as exc:
                GLib.idle_add(self._on_restore_done, None, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_restore_done(self, result: Optional[dict], error: Optional[str]) -> bool:
        self._busy = False
        if error:
            self._show_error("Restore Failed", error)
        else:
            restored = (result or {}).get("restored") or []
            if restored:
                self._show_toast(
                    f"Restored default Ubuntu login ({', '.join(restored)})."
                )
            else:
                self._show_toast("Ubuntu PAM files were already at default settings.")
        self._refresh_full()
        return False

    def _on_inspect_pam(self, *_args) -> None:
        dlg = PamInspectorDialog(parent=self, backend=self._backend)
        dlg.present()

    def _on_copy_polkit_fix(self, *_args) -> None:
        cmd = self._backend.fix_polkit_command()
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(cmd)
        self._show_toast("Polkit fix command copied! Run it once in Terminal with sudo.")

    def _on_copy_recovery(self, *_args) -> None:
        cmd = self._backend.emergency_restore_command()
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(cmd)
        self._show_toast("Emergency recovery command copied to clipboard.")

    def _apply_theme_choice(self, choice: str, persist: bool = True) -> None:
        if choice not in ("system", "light", "dark"):
            choice = "system"
        if hasattr(self, "_theme_action"):
            self._theme_action.set_state(GLib.Variant.new_string(choice))
        style_mgr = Adw.StyleManager.get_default()
        if choice == "light":
            style_mgr.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        elif choice == "dark":
            style_mgr.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        else:
            style_mgr.set_color_scheme(Adw.ColorScheme.DEFAULT)
        if persist:
            self._user_settings.theme = choice
            self._user_settings = save_user_settings(
                self._user_settings, gsettings=self._gsettings
            )
            self._last_settings_mtime = settings_mtime_ns()

    def _on_theme_selected(self, _action: Gio.SimpleAction, param: GLib.Variant) -> None:
        self._apply_theme_choice(param.get_string(), persist=True)

    def _on_about(self, *_args) -> None:
        about = Adw.AboutWindow(
            transient_for=self,
            application_name=APP_NAME,
            version=__version__,
            developer_name="Grouvya",
            website="https://github.com/Grouvya/FlipperLogin",
            issue_url="https://github.com/Grouvya/FlipperLogin/issues",
            comments=(
                "Log in to Ubuntu using your Flipper Zero's built-in FIDO U2F app "
                "instead of typing your password."
            ),
            license_type=Gtk.License.MIT_X11,
            application_icon="flipper-login",
        )
        about.add_link("Support on Revolut", "https://revolut.me/grouvya")
        about.present()
