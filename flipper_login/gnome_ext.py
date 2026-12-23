"""GNOME Shell detection and companion extension installation helpers."""

from __future__ import annotations

import ast
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

EXTENSION_UUID = "flipper-login@grouvya.github.io"
USER_EXT_DIR = Path.home() / ".local" / "share" / "gnome-shell" / "extensions" / EXTENSION_UUID
SYSTEM_EXT_DIR = Path("/usr/share/gnome-shell/extensions") / EXTENSION_UUID


@dataclass(frozen=True)
class ExtensionStatus:
    gnome_available: bool
    installed_scope: Optional[str]  # "system", "user", or None
    installed_path: Optional[Path]
    enabled: bool
    bundled_source: Optional[Path]
    in_snap: bool


def is_gnome_available() -> bool:
    """Return True if GNOME Shell appears to be installed or active on this machine."""
    if shutil.which("gnome-shell"):
        return True
    if Path("/usr/share/gnome-shell").is_dir():
        return True
    desktop = (
        os.environ.get("XDG_CURRENT_DESKTOP", "")
        + ":"
        + os.environ.get("XDG_SESSION_DESKTOP", "")
    ).lower()
    return "gnome" in desktop or "ubuntu" in desktop


def find_bundled_extension_dir() -> Optional[Path]:
    """Locate bundled GNOME Shell extension source files (source checkout, .deb, or Snap)."""
    pkg_root = Path(__file__).resolve().parent.parent
    candidates = [
        pkg_root / "gnome-extension" / EXTENSION_UUID,
        SYSTEM_EXT_DIR,
    ]
    snap_dir = os.environ.get("SNAP")
    if snap_dir:
        candidates.append(Path(snap_dir) / "share" / "gnome-shell" / "extensions" / EXTENSION_UUID)
    candidates.append(
        Path("/snap/flipper-login/current/share/gnome-shell/extensions") / EXTENSION_UUID
    )

    for c in candidates:
        if (c / "metadata.json").is_file() and (c / "extension.js").is_file():
            return c
    return None


def _read_enabled_extensions() -> list[str]:
    if not shutil.which("gsettings"):
        return []
    try:
        proc = subprocess.run(
            ["gsettings", "get", "org.gnome.shell", "enabled-extensions"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode != 0:
            return []
        raw = proc.stdout.strip()
        if raw.startswith("@as"):
            return []
        parsed = ast.literal_eval(raw)
        return [str(x) for x in parsed] if isinstance(parsed, list) else []
    except Exception:
        return []


def _enable_in_gsettings() -> bool:
    if not shutil.which("gsettings"):
        return False
    enabled = _read_enabled_extensions()
    if EXTENSION_UUID not in enabled:
        enabled.append(EXTENSION_UUID)
    try:
        proc = subprocess.run(
            ["gsettings", "set", "org.gnome.shell", "enabled-extensions", repr(enabled)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False


def get_extension_status() -> ExtensionStatus:
    gnome = is_gnome_available()
    in_snap = os.environ.get("SNAP_NAME") == "flipper-login"
    bundled = find_bundled_extension_dir()

    installed_scope: Optional[str] = None
    installed_path: Optional[Path] = None
    if (USER_EXT_DIR / "metadata.json").is_file():
        installed_scope = "user"
        installed_path = USER_EXT_DIR
    elif (SYSTEM_EXT_DIR / "metadata.json").is_file():
        installed_scope = "system"
        installed_path = SYSTEM_EXT_DIR

    enabled = EXTENSION_UUID in _read_enabled_extensions()
    return ExtensionStatus(
        gnome_available=gnome,
        installed_scope=installed_scope,
        installed_path=installed_path,
        enabled=enabled,
        bundled_source=bundled,
        in_snap=in_snap,
    )


def snap_host_install_command() -> str:
    src = f"/snap/flipper-login/current/share/gnome-shell/extensions/{EXTENSION_UUID}"
    dst = f"$HOME/.local/share/gnome-shell/extensions/{EXTENSION_UUID}"
    return (
        f'mkdir -p "$HOME/.local/share/gnome-shell/extensions" && '
        f'rm -rf "{dst}" && cp -r "{src}" "{dst}" && '
        f"gnome-extensions enable {EXTENSION_UUID} || true"
    )


def install_or_enable_extension() -> Tuple[bool, str]:
    """Install (if needed) and enable the Flipper Login GNOME Shell extension for the current user."""
    status = get_extension_status()
    if not status.gnome_available:
        return False, "GNOME Shell was not detected on this desktop environment."

    if status.in_snap:
        return (
            False,
            "Snap strict confinement blocks writing directly to ~/.local/share/gnome-shell/extensions. "
            f"Run this once in Terminal:\n{snap_host_install_command()}",
        )

    # If installed system-wide (.deb), simply remove stale user override (if older) and enable
    if status.installed_scope == "system":
        if shutil.which("gnome-extensions"):
            subprocess.run(["gnome-extensions", "enable", EXTENSION_UUID], check=False)
        _enable_in_gsettings()
        return (
            True,
            "Enabled Flipper Login GNOME extension (log out and back in if it doesn't appear immediately).",
        )

    src = status.bundled_source
    if src is None:
        return False, "Bundled GNOME Shell extension files were not found."

    try:
        USER_EXT_DIR.parent.mkdir(parents=True, exist_ok=True)
        if USER_EXT_DIR.exists():
            shutil.rmtree(USER_EXT_DIR)
        shutil.copytree(src, USER_EXT_DIR)

        for root_dir, dirs, files in os.walk(USER_EXT_DIR):
            os.chmod(root_dir, 0o755)
            for d in dirs:
                os.chmod(Path(root_dir) / d, 0o755)
            for f in files:
                os.chmod(Path(root_dir) / f, 0o644)

        schemas_dir = USER_EXT_DIR / "schemas"
        if schemas_dir.is_dir() and not (schemas_dir / "gschemas.compiled").is_file():
            if shutil.which("glib-compile-schemas"):
                subprocess.run(["glib-compile-schemas", str(schemas_dir)], check=False)

        if shutil.which("gnome-extensions"):
            subprocess.run(["gnome-extensions", "enable", EXTENSION_UUID], check=False)
        _enable_in_gsettings()
        return (
            True,
            "Installed and enabled Flipper Login GNOME extension! Log out and back in once on Wayland to load it.",
        )
    except OSError as exc:
        return False, f"Failed to install GNOME extension: {exc}"
