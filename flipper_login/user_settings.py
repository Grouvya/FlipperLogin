"""Shared user preferences synchronized bidirectionally between the GTK4 App and GNOME Shell Extension.

Architecture:
  - When the GNOME Shell extension schema (`org.gnome.shell.extensions.flipper-login`) is
    installed (either in `/usr/share/gnome-shell/extensions/...` or `~/.local/share/...`),
    **GSettings (dconf)** is the live D-Bus source of truth so changes in the GTK4 App,
    GNOME top-bar menu, and GNOME Extension Preferences propagate in <1ms with zero drift.
  - Every save also mirrors atomically to `~/.config/flipper-login/settings.json` so
    non-GNOME desktops (KDE/XFCE/Sway) retain full persistence without GSettings.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

DEFAULT_SETTINGS_PATH = Path.home() / ".config" / "flipper-login" / "settings.json"
EXTENSION_SCHEMA_ID = "org.gnome.shell.extensions.flipper-login"
EXTENSION_SCHEMA_DIRS = (
    Path.home()
    / ".local"
    / "share"
    / "gnome-shell"
    / "extensions"
    / "flipper-login@grouvya.github.io"
    / "schemas",
    Path("/usr/share/gnome-shell/extensions/flipper-login@grouvya.github.io/schemas"),
    Path("/snap/flipper-login/current/share/gnome-shell/extensions/flipper-login@grouvya.github.io/schemas"),
)

VALID_THEMES = ("system", "light", "dark")


@dataclass
class UserSettings:
    theme: str = "system"
    show_status_label: bool = False
    hide_when_disconnected: bool = False
    notify_on_change: bool = True
    session_unplug_lock: bool = False
    poll_interval: int = 2

    def normalized(self) -> "UserSettings":
        theme = self.theme if self.theme in VALID_THEMES else "system"
        poll = max(1, min(10, int(self.poll_interval)))
        return UserSettings(
            theme=theme,
            show_status_label=bool(self.show_status_label),
            hide_when_disconnected=bool(self.hide_when_disconnected),
            notify_on_change=bool(self.notify_on_change),
            session_unplug_lock=bool(self.session_unplug_lock),
            poll_interval=poll,
        )


def open_extension_gsettings():
    """Return a Gio.Settings instance for the GNOME extension schema if installed, else None."""
    try:
        from gi.repository import Gio
    except Exception:
        return None

    best_gs = None
    for schema_dir in EXTENSION_SCHEMA_DIRS:
        compiled = schema_dir / "gschemas.compiled"
        if not compiled.is_file():
            continue
        try:
            source = Gio.SettingsSchemaSource.new_from_directory(
                str(schema_dir),
                Gio.SettingsSchemaSource.get_default(),
                False,
            )
            schema = source.lookup(EXTENSION_SCHEMA_ID, True)
            if schema is not None:
                gs = Gio.Settings.new_full(schema, None, None)
                # Prefer a schema that includes the newest `theme` key
                if schema.has_key("theme"):
                    return gs
                if best_gs is None:
                    best_gs = gs
        except Exception:
            continue
    return best_gs


def read_gsettings(gsettings) -> UserSettings:
    """Read all supported keys from a Gio.Settings instance."""
    settings = UserSettings()
    schema = gsettings.props.settings_schema
    if schema.has_key("theme"):
        settings.theme = gsettings.get_string("theme")
    if schema.has_key("show-status-label"):
        settings.show_status_label = gsettings.get_boolean("show-status-label")
    if schema.has_key("hide-when-disconnected"):
        settings.hide_when_disconnected = gsettings.get_boolean("hide-when-disconnected")
    if schema.has_key("notify-on-change"):
        settings.notify_on_change = gsettings.get_boolean("notify-on-change")
    if schema.has_key("session-unplug-lock"):
        settings.session_unplug_lock = gsettings.get_boolean("session-unplug-lock")
    if schema.has_key("poll-interval"):
        settings.poll_interval = gsettings.get_int("poll-interval")
    return settings.normalized()


def write_gsettings(settings: UserSettings, gsettings) -> None:
    """Write changed values into Gio.Settings (avoids redundant dconf writes)."""
    schema = gsettings.props.settings_schema
    norm = settings.normalized()
    if schema.has_key("theme") and gsettings.get_string("theme") != norm.theme:
        gsettings.set_string("theme", norm.theme)
    if (
        schema.has_key("show-status-label")
        and gsettings.get_boolean("show-status-label") != norm.show_status_label
    ):
        gsettings.set_boolean("show-status-label", norm.show_status_label)
    if (
        schema.has_key("hide-when-disconnected")
        and gsettings.get_boolean("hide-when-disconnected") != norm.hide_when_disconnected
    ):
        gsettings.set_boolean("hide-when-disconnected", norm.hide_when_disconnected)
    if (
        schema.has_key("notify-on-change")
        and gsettings.get_boolean("notify-on-change") != norm.notify_on_change
    ):
        gsettings.set_boolean("notify-on-change", norm.notify_on_change)
    if (
        schema.has_key("session-unplug-lock")
        and gsettings.get_boolean("session-unplug-lock") != norm.session_unplug_lock
    ):
        gsettings.set_boolean("session-unplug-lock", norm.session_unplug_lock)
    if (
        schema.has_key("poll-interval")
        and gsettings.get_int("poll-interval") != norm.poll_interval
    ):
        gsettings.set_int("poll-interval", norm.poll_interval)


def _read_json(path: Path) -> Optional[UserSettings]:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return UserSettings(
                theme=str(raw.get("theme", "system")),
                show_status_label=bool(raw.get("show_status_label", False)),
                hide_when_disconnected=bool(raw.get("hide_when_disconnected", False)),
                notify_on_change=bool(raw.get("notify_on_change", True)),
                session_unplug_lock=bool(raw.get("session_unplug_lock", False)),
                poll_interval=int(raw.get("poll_interval", 2)),
            ).normalized()
    except (OSError, ValueError, TypeError):
        pass
    return None


def _write_json(settings: UserSettings, path: Path) -> None:
    norm = settings.normalized()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(asdict(norm), indent=2, sort_keys=True) + "\n"

    existing_text: Optional[str] = None
    if path.is_file():
        try:
            existing_text = path.read_text(encoding="utf-8")
        except OSError:
            existing_text = None

    if existing_text == payload:
        return

    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def load_user_settings(
    path: Path = DEFAULT_SETTINGS_PATH,
    sync_gsettings: bool = True,
    gsettings=None,
) -> UserSettings:
    """Load shared settings: prefers live GSettings when installed, falling back to JSON."""
    if sync_gsettings:
        gs = gsettings if gsettings is not None else open_extension_gsettings()
        if gs is not None:
            loaded = read_gsettings(gs)
            try:
                _write_json(loaded, path)
            except OSError:
                pass
            return loaded

    from_json = _read_json(path)
    return from_json if from_json is not None else UserSettings()


def save_user_settings(
    settings: UserSettings,
    path: Path = DEFAULT_SETTINGS_PATH,
    sync_gsettings: bool = True,
    gsettings=None,
) -> UserSettings:
    """Save shared settings to GSettings (live D-Bus broadcast) and mirror atomically to JSON."""
    norm = settings.normalized()
    if sync_gsettings:
        gs = gsettings if gsettings is not None else open_extension_gsettings()
        if gs is not None:
            try:
                write_gsettings(norm, gs)
            except Exception:
                pass

    _write_json(norm, path)
    return norm


def settings_mtime_ns(path: Path = DEFAULT_SETTINGS_PATH) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0
