"""Pure PAM configuration parser/editor, u2f_keys manager, udev rules, and backup engine.

All PAM edits are strictly delimited by `# BEGIN flipper-login` / `# END flipper-login`
markers, validated before atomic replacement, and backed up before modification.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import (
    AUTHFILE_PATH,
    BACKUP_DIR,
    METADATA_PATH,
    PAM_U2F_APPID,
    PAM_U2F_ORIGIN,
    POLKIT_HELPER_DROPIN_PATH,
    POLKIT_HELPER_UNIT_PATH,
    UDEV_RULE_PATH,
    UNPLUG_LOCK_UDEV_RULE_PATH,
)

MARKER_BEGIN = "# BEGIN flipper-login (managed — do not edit manually)"
MARKER_END = "# END flipper-login"


class AuthMode(str, Enum):
    STANDALONE = "standalone"  # Flipper ONLY: no password fallback; prompts to plug in Flipper
    SUFFICIENT = "sufficient"  # Passwordless: Flipper OR password fallback
    REQUIRED = "required"  # Two-factor: Password AND Flipper


@dataclass(frozen=True)
class PamServiceSpec:
    service_id: str
    title: str
    description: str
    etc_path: str
    vendor_fallback_path: Optional[str] = None
    recommended: bool = False


PAM_SERVICES: Tuple[PamServiceSpec, ...] = (
    PamServiceSpec(
        service_id="gdm-password",
        title="Desktop Login & Lock Screen (GDM)",
        description="Unlock Ubuntu login screen and lock screen with your Flipper Zero.",
        etc_path="/etc/pam.d/gdm-password",
        vendor_fallback_path="/usr/lib/pam.d/gdm-password",
        recommended=True,
    ),
    PamServiceSpec(
        service_id="sudo",
        title="Terminal sudo Commands",
        description="Authorize sudo commands in the terminal with your Flipper Zero.",
        etc_path="/etc/pam.d/sudo",
        vendor_fallback_path="/usr/lib/pam.d/sudo",
        recommended=False,
    ),
    PamServiceSpec(
        service_id="polkit-1",
        title="GUI Admin Prompts (Polkit)",
        description="Approve Ubuntu desktop administrator dialogs with your Flipper Zero.",
        etc_path="/etc/pam.d/polkit-1",
        vendor_fallback_path="/usr/lib/pam.d/polkit-1",
        recommended=False,
    ),
    PamServiceSpec(
        service_id="login",
        title="Console / TTY Login",
        description="Log in on virtual Linux consoles (Ctrl+Alt+F3..F6). Keep OFF for emergency password recovery.",
        etc_path="/etc/pam.d/login",
        vendor_fallback_path="/usr/lib/pam.d/login",
        recommended=False,
    ),
)

PAM_SERVICES_BY_ID: Dict[str, PamServiceSpec] = {s.service_id: s for s in PAM_SERVICES}


@dataclass
class KeyRecord:
    key_id: str  # Stable 12-char sha256 fingerprint of the raw key token
    username: str
    label: str
    added_at: str
    raw_token: str  # "KeyHandle,UserKey,CoseType,Options"


@dataclass
class ServiceState:
    service_id: str
    available: bool
    enabled: bool
    mode: Optional[AuthMode]
    active_path: Optional[str]


def compute_key_id(raw_token: str) -> str:
    """Compute a short deterministic fingerprint for a single U2F key token."""
    return hashlib.sha256(raw_token.strip().encode("utf-8")).hexdigest()[:12]


def sanitize_pam_label(label: str) -> str:
    """Sanitize a Flipper Zero device name for safe inclusion inside PAM [...] arguments."""
    cleaned = re.sub(r"[\r\n]+", " ", (label or "").strip())
    cleaned = re.sub(r"[\[\]\"'`\\]", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:48] if cleaned else "Flipper Zero"


def format_unplug_prompt(device_name: str, service_id: Optional[str] = None) -> str:
    """Build the interactive lock/login prompt asking the user to plug in their Flipper Zero.

    GNOME Shell's Polkit dialog (polkitAgent.js) ignores empty Enter submissions
    (`if (response.length === 0) return;`), so for polkit-1 we instruct the user
    to type any character before pressing Enter.
    """
    safe = sanitize_pam_label(device_name)
    if service_id == "polkit-1":
        return f"Plug in {safe} (open Apps -> USB -> U2F), type any key and press Enter"
    return f"Plug in {safe} to unlock (open Apps -> USB -> U2F, then press Enter)"


def format_cue_prompt(device_name: str) -> str:
    """Build the cue prompt asking the user to press OK on their Flipper Zero."""
    safe = sanitize_pam_label(device_name)
    return f"Press OK on {safe}..."


def parse_pamu2fcfg_output(output: str, expected_user: str) -> str:
    """Extract the raw key token ('KeyHandle,UserKey,...') from pamu2fcfg stdout."""
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    if not lines:
        raise ValueError("pamu2fcfg produced no output.")
    line = lines[-1]
    if ":" not in line:
        raise ValueError("Unexpected pamu2fcfg output format (missing ':').")

    user_part, token_part = line.split(":", 1)
    if user_part and user_part != expected_user:
        raise ValueError(
            f"pamu2fcfg returned user '{user_part}', expected '{expected_user}'."
        )

    token = token_part.strip()
    parts = token.split(",")
    if len(parts) < 2 or not parts[0] or not parts[1]:
        raise ValueError("Invalid U2F key token returned by pamu2fcfg.")
    return token


def parse_u2f_keys(content: str) -> Dict[str, List[str]]:
    """Parse an authfile into {username: [raw_token, ...]}."""
    users: Dict[str, List[str]] = {}
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(":")
        username = parts[0].strip()
        if not username:
            continue
        tokens = [t.strip() for t in parts[1:] if t.strip()]
        if tokens:
            users.setdefault(username, [])
            for tok in tokens:
                if tok not in users[username]:
                    users[username].append(tok)
    return users


def format_u2f_keys(users: Dict[str, List[str]]) -> str:
    """Serialize {username: [raw_token, ...]} into pam_u2f authfile format."""
    lines: List[str] = []
    for username in sorted(users.keys()):
        tokens = [t.strip() for t in users[username] if t.strip()]
        if tokens:
            lines.append(f"{username}:" + ":".join(tokens))
    return ("\n".join(lines) + "\n") if lines else ""


def load_user_keys(
    username: str,
    authfile_path: Path = Path(AUTHFILE_PATH),
    metadata_path: Path = Path(METADATA_PATH),
) -> List[KeyRecord]:
    """Read registered U2F keys for `username`, enriched with human labels from metadata."""
    if not authfile_path.is_file():
        return []
    try:
        content = authfile_path.read_text(encoding="utf-8")
    except OSError:
        return []

    parsed = parse_u2f_keys(content)
    tokens = parsed.get(username, [])
    meta = _load_metadata(metadata_path)
    meta_keys = meta.get("keys", {})

    records: List[KeyRecord] = []
    for idx, tok in enumerate(tokens, start=1):
        kid = compute_key_id(tok)
        info = meta_keys.get(kid, {})
        records.append(
            KeyRecord(
                key_id=kid,
                username=username,
                label=info.get("label") or f"Flipper Zero #{idx}",
                added_at=info.get("added_at") or "",
                raw_token=tok,
            )
        )
    return records


def get_primary_device_name(
    username: Optional[str] = None,
    authfile_path: Path = Path(AUTHFILE_PATH),
    metadata_path: Path = Path(METADATA_PATH),
) -> str:
    """Return the label of the primary registered Flipper Zero for PAM prompts."""
    if username:
        keys = load_user_keys(username, authfile_path=authfile_path, metadata_path=metadata_path)
        if keys:
            return sanitize_pam_label(keys[0].label)

    meta = _load_metadata(metadata_path)
    for info in meta.get("keys", {}).values():
        if isinstance(info, dict) and info.get("label"):
            return sanitize_pam_label(str(info["label"]))
    return "Flipper Zero"


def _load_metadata(metadata_path: Path) -> dict:
    if not metadata_path.is_file():
        return {"keys": {}, "created_overrides": []}
    try:
        data = json.loads(metadata_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("keys", {})
            data.setdefault("created_overrides", [])
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"keys": {}, "created_overrides": []}


def _atomic_write_text(
    path: Path, content: str, mode: int = 0o644, dir_mode: Optional[int] = None
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if dir_mode is not None:
        try:
            os.chmod(path.parent, dir_mode)
        except OSError:
            pass
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def add_user_key(
    username: str,
    raw_token: str,
    label: str,
    authfile_path: Path = Path(AUTHFILE_PATH),
    metadata_path: Path = Path(METADATA_PATH),
) -> KeyRecord:
    """Add a U2F key token for `username` and record its label in metadata."""
    token = raw_token.strip()
    if ":" in token or "\n" in token or "," not in token:
        raise ValueError("Invalid U2F key token.")

    existing = (
        parse_u2f_keys(authfile_path.read_text(encoding="utf-8"))
        if authfile_path.is_file()
        else {}
    )
    user_tokens = existing.setdefault(username, [])
    if token not in user_tokens:
        user_tokens.append(token)

    _atomic_write_text(authfile_path, format_u2f_keys(existing), mode=0o644, dir_mode=0o755)

    kid = compute_key_id(token)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    meta = _load_metadata(metadata_path)
    meta["keys"][kid] = {
        "username": username,
        "label": label.strip() or "Flipper Zero",
        "added_at": now_iso,
    }
    _atomic_write_text(metadata_path, json.dumps(meta, indent=2) + "\n", mode=0o644)

    return KeyRecord(
        key_id=kid,
        username=username,
        label=meta["keys"][kid]["label"],
        added_at=now_iso,
        raw_token=token,
    )


def remove_user_key(
    username: str,
    key_id: str,
    authfile_path: Path = Path(AUTHFILE_PATH),
    metadata_path: Path = Path(METADATA_PATH),
) -> bool:
    """Remove a registered U2F key by its 12-char key_id. Returns True if removed."""
    if not authfile_path.is_file():
        return False

    existing = parse_u2f_keys(authfile_path.read_text(encoding="utf-8"))
    user_tokens = existing.get(username, [])
    kept = [t for t in user_tokens if compute_key_id(t) != key_id]
    if len(kept) == len(user_tokens):
        return False

    if kept:
        existing[username] = kept
    else:
        existing.pop(username, None)

    _atomic_write_text(authfile_path, format_u2f_keys(existing), mode=0o644, dir_mode=0o755)

    meta = _load_metadata(metadata_path)
    meta["keys"].pop(key_id, None)
    _atomic_write_text(metadata_path, json.dumps(meta, indent=2) + "\n", mode=0o644)
    return True


def build_pam_u2f_block(
    mode: AuthMode,
    authfile_path: str = AUTHFILE_PATH,
    origin: str = PAM_U2F_ORIGIN,
    appid: str = PAM_U2F_APPID,
    device_name: str = "Flipper Zero",
    service_id: Optional[str] = None,
) -> str:
    """Build the managed PAM block to insert into a service file.

    Security notes:
      - `nouserok` returns PAM_SUCCESS in pam_u2f when a user is absent from authfile,
        so it is ONLY used in `required` (2FA) mode AFTER password verification.
      - `authpending_file=` disables writing to /run/user/$UID/pam-u2f-authpending,
        avoiding permission issues inside ProtectSystem=strict systemd units (Polkit).
      - In `standalone` mode:
          Line 1 unlocks immediately if the Flipper Zero is already plugged in (U2F open).
          Line 2 prompts `Plug in <device_name> ...` if unplugged, and uses `default=die`
          so PAM NEVER falls back to `@include common-auth` (password) for registered users.
    """
    cue_text = format_cue_prompt(device_name)
    unplug_text = format_unplug_prompt(device_name, service_id=service_id)
    common_args = (
        f"authfile={authfile_path} "
        f"origin={origin} "
        f"appid={appid} "
        f"authpending_file= "
        f"cue [cue_prompt={cue_text}]"
    )

    if mode == AuthMode.STANDALONE:
        line1 = (
            f"auth [success=done user_unknown=ignore default=ignore] pam_u2f.so {common_args}"
        )
        line2 = (
            f"auth [success=done user_unknown=ignore default=die] pam_u2f.so "
            f"{common_args} interactive [prompt={unplug_text}]"
        )
        return f"{MARKER_BEGIN}\n{line1}\n{line2}\n{MARKER_END}"

    if mode == AuthMode.SUFFICIENT:
        pam_line = f"auth sufficient pam_u2f.so {common_args}"
        return f"{MARKER_BEGIN}\n{pam_line}\n{MARKER_END}"

    # AuthMode.REQUIRED (2FA: password verified first, then Flipper Zero)
    pam_line = f"auth required pam_u2f.so {common_args} nouserok"
    return f"{MARKER_BEGIN}\n{pam_line}\n{MARKER_END}"


def strip_managed_block(content: str) -> Tuple[str, bool]:
    """Remove any existing flipper-login managed block from PAM file text."""
    lines = content.splitlines(keepends=True)
    out: List[str] = []
    in_block = False
    found = False

    for line in lines:
        stripped = line.strip()
        if stripped == MARKER_BEGIN or stripped.startswith("# BEGIN flipper-login"):
            in_block = True
            found = True
            continue
        if in_block:
            if stripped == MARKER_END or stripped.startswith("# END flipper-login"):
                in_block = False
            continue
        out.append(line)

    if in_block:
        raise ValueError("Corrupted flipper-login PAM block (missing END marker).")
    return "".join(out), found


def inspect_pam_content(content: str) -> Tuple[bool, Optional[AuthMode]]:
    """Inspect a PAM file's contents and report whether flipper-login is enabled and its mode."""
    in_block = False
    block_lines: List[str] = []
    for line in content.splitlines():
        stripped = line.strip()
        if stripped == MARKER_BEGIN or stripped.startswith("# BEGIN flipper-login"):
            in_block = True
            continue
        if in_block:
            if stripped == MARKER_END or stripped.startswith("# END flipper-login"):
                break
            if "pam_u2f.so" in stripped:
                block_lines.append(stripped)

    if not block_lines:
        return False, None

    joined = "\n".join(block_lines)
    if "default=die" in joined:
        return True, AuthMode.STANDALONE
    for ln in block_lines:
        parts = ln.split()
        if len(parts) >= 2 and parts[0] == "auth":
            if parts[1] == AuthMode.REQUIRED.value:
                return True, AuthMode.REQUIRED
            if parts[1] == AuthMode.SUFFICIENT.value:
                return True, AuthMode.SUFFICIENT
    return True, AuthMode.SUFFICIENT


def apply_pam_block_to_content(
    content: str,
    enabled: bool,
    mode: AuthMode = AuthMode.STANDALONE,
    authfile_path: str = AUTHFILE_PATH,
    device_name: str = "Flipper Zero",
    service_id: Optional[str] = None,
) -> str:
    """Pure transformation: insert, update, or remove the flipper-login PAM block.

    Placement:
      - `standalone` & `sufficient`: immediately BEFORE `@include common-auth`
      - `required` (2FA): immediately AFTER `@include common-auth`
    """
    cleaned, _ = strip_managed_block(content)
    if not enabled:
        return cleaned

    block = (
        build_pam_u2f_block(
            mode=mode,
            authfile_path=authfile_path,
            device_name=device_name,
            service_id=service_id,
        )
        + "\n"
    )
    lines = cleaned.splitlines(keepends=True)

    include_idx: Optional[int] = None
    for idx, line in enumerate(lines):
        if line.strip() == "@include common-auth":
            include_idx = idx
            break

    if include_idx is None:
        raise ValueError(
            "Safety check failed: '@include common-auth' not found in PAM file."
        )

    insert_at = include_idx if mode in (AuthMode.STANDALONE, AuthMode.SUFFICIENT) else include_idx + 1
    new_lines = lines[:insert_at] + [block] + lines[insert_at:]
    result = "".join(new_lines)

    if "@include common-auth" not in result:
        raise ValueError("Safety check failed: '@include common-auth' missing after edit.")
    return result


def inspect_service_state(
    spec: PamServiceSpec,
    pam_etc_dir: Optional[Path] = None,
    pam_vendor_dir: Optional[Path] = None,
) -> ServiceState:
    """Inspect a PAM service on disk without modifying anything."""
    etc_path = (
        (pam_etc_dir / Path(spec.etc_path).name) if pam_etc_dir else Path(spec.etc_path)
    )
    vendor_path: Optional[Path] = None
    if spec.vendor_fallback_path:
        vendor_path = (
            (pam_vendor_dir / Path(spec.vendor_fallback_path).name)
            if pam_vendor_dir
            else Path(spec.vendor_fallback_path)
        )

    active_path: Optional[Path] = None
    if etc_path.is_file():
        active_path = etc_path
    elif vendor_path and vendor_path.is_file():
        active_path = vendor_path

    if active_path is None:
        return ServiceState(
            service_id=spec.service_id,
            available=False,
            enabled=False,
            mode=None,
            active_path=None,
        )

    try:
        content = active_path.read_text(encoding="utf-8")
    except OSError:
        return ServiceState(
            service_id=spec.service_id,
            available=True,
            enabled=False,
            mode=None,
            active_path=str(active_path),
        )

    enabled, mode = inspect_pam_content(content)
    return ServiceState(
        service_id=spec.service_id,
        available=True,
        enabled=enabled,
        mode=mode,
        active_path=str(active_path),
    )


def backup_pam_file(
    service_id: str,
    source_path: Path,
    backup_dir: Path = Path(BACKUP_DIR),
) -> Path:
    """Create both a permanent `.original` backup (first touch) and a timestamped backup."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    orig_backup = backup_dir / f"{service_id}.original"
    if not orig_backup.exists():
        shutil.copy2(source_path, orig_backup)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    snap_backup = backup_dir / f"{service_id}.{stamp}.bak"
    shutil.copy2(source_path, snap_backup)
    return snap_backup


def configure_pam_service(
    service_id: str,
    enabled: bool,
    mode: AuthMode = AuthMode.STANDALONE,
    device_name: Optional[str] = None,
    authfile_path: Path = Path(AUTHFILE_PATH),
    metadata_path: Path = Path(METADATA_PATH),
    backup_dir: Path = Path(BACKUP_DIR),
    pam_etc_dir: Optional[Path] = None,
    pam_vendor_dir: Optional[Path] = None,
) -> ServiceState:
    """Safely enable or disable Flipper Login on a PAM service with backup + validation."""
    if service_id not in PAM_SERVICES_BY_ID:
        raise ValueError(f"Unknown PAM service: {service_id}")

    spec = PAM_SERVICES_BY_ID[service_id]
    etc_path = (
        (pam_etc_dir / Path(spec.etc_path).name) if pam_etc_dir else Path(spec.etc_path)
    )
    vendor_path: Optional[Path] = None
    if spec.vendor_fallback_path:
        vendor_path = (
            (pam_vendor_dir / Path(spec.vendor_fallback_path).name)
            if pam_vendor_dir
            else Path(spec.vendor_fallback_path)
        )

    if enabled:
        if not authfile_path.is_file() or not parse_u2f_keys(
            authfile_path.read_text(encoding="utf-8")
        ):
            raise RuntimeError(
                "Cannot enable Flipper Login before at least one Flipper Zero U2F key is registered."
            )

    resolved_name = sanitize_pam_label(
        device_name
        or get_primary_device_name(
            authfile_path=authfile_path,
            metadata_path=metadata_path,
        )
    )

    meta = _load_metadata(metadata_path)
    created_overrides: List[str] = list(meta.get("created_overrides", []))

    if etc_path.is_file():
        source_path = etc_path
    elif vendor_path and vendor_path.is_file():
        if not enabled:
            return inspect_service_state(spec, pam_etc_dir, pam_vendor_dir)
        source_path = vendor_path
        if service_id not in created_overrides:
            created_overrides.append(service_id)
    else:
        raise FileNotFoundError(
            f"PAM service file not found for '{service_id}' ({etc_path})."
        )

    original_text = source_path.read_text(encoding="utf-8")
    backup_pam_file(service_id, source_path, backup_dir=backup_dir)

    updated_text = apply_pam_block_to_content(
        original_text,
        enabled=enabled,
        mode=mode,
        authfile_path=str(authfile_path),
        device_name=resolved_name,
        service_id=service_id,
    )

    if (
        not enabled
        and service_id in created_overrides
        and vendor_path
        and vendor_path.is_file()
        and updated_text == vendor_path.read_text(encoding="utf-8")
    ):
        etc_path.unlink(missing_ok=True)
        created_overrides = [s for s in created_overrides if s != service_id]
    else:
        _atomic_write_text(etc_path, updated_text, mode=0o644)

    meta["created_overrides"] = created_overrides
    _atomic_write_text(metadata_path, json.dumps(meta, indent=2) + "\n", mode=0o644)

    return inspect_service_state(spec, pam_etc_dir, pam_vendor_dir)


def restore_all_pam_services(
    metadata_path: Path = Path(METADATA_PATH),
    backup_dir: Path = Path(BACKUP_DIR),
    pam_etc_dir: Optional[Path] = None,
    pam_vendor_dir: Optional[Path] = None,
    unplug_rule_path: Optional[Path] = Path(UNPLUG_LOCK_UDEV_RULE_PATH),
    polkit_dropin_path: Optional[Path] = Path(POLKIT_HELPER_DROPIN_PATH),
) -> List[str]:
    """Safely remove Flipper Login from all managed PAM services, unplug auto-lock, and Polkit drop-in."""
    restored: List[str] = []
    meta = _load_metadata(metadata_path)
    created_overrides: List[str] = list(meta.get("created_overrides", []))

    for spec in PAM_SERVICES:
        etc_path = (
            (pam_etc_dir / Path(spec.etc_path).name)
            if pam_etc_dir
            else Path(spec.etc_path)
        )
        vendor_path = (
            (
                (pam_vendor_dir / Path(spec.vendor_fallback_path).name)
                if pam_vendor_dir
                else Path(spec.vendor_fallback_path)
            )
            if spec.vendor_fallback_path
            else None
        )
        if not etc_path.is_file():
            continue

        content = etc_path.read_text(encoding="utf-8")
        cleaned, found = strip_managed_block(content)
        if not found:
            continue

        backup_pam_file(spec.service_id, etc_path, backup_dir=backup_dir)
        if (
            spec.service_id in created_overrides
            and vendor_path
            and vendor_path.is_file()
            and cleaned == vendor_path.read_text(encoding="utf-8")
        ):
            etc_path.unlink(missing_ok=True)
            created_overrides = [s for s in created_overrides if s != spec.service_id]
        else:
            _atomic_write_text(etc_path, cleaned, mode=0o644)
        restored.append(spec.service_id)

    if unplug_rule_path and unplug_rule_path.is_file():
        unplug_rule_path.unlink(missing_ok=True)

    if polkit_dropin_path:
        configure_polkit_hidraw_dropin(enabled=False, dropin_path=polkit_dropin_path)

    if metadata_path.parent.exists():
        meta["created_overrides"] = created_overrides
        _atomic_write_text(metadata_path, json.dumps(meta, indent=2) + "\n", mode=0o644)
    return restored


def udev_rule_content() -> str:
    """Return udev rules granting local active session (uaccess) access to Flipper Zero U2F."""
    return (
        "# Flipper Zero FIDO U2F hidraw access for local desktop users (managed by Flipper Login)\n"
        'KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="0483", ATTRS{idProduct}=="5741", TAG+="uaccess"\n'
    )


def install_udev_rule(rule_path: Path = Path(UDEV_RULE_PATH)) -> None:
    _atomic_write_text(rule_path, udev_rule_content(), mode=0o644)


def unplug_lock_udev_rule_content(script_path: Path) -> str:
    """Return a udev rule that locks Ubuntu sessions when Flipper Zero is unplugged.

    Uses `--collect` without a fixed unit name so rapid USB mode-switch events
    (0483:5740 <-> 0483:5741) never collide in systemd-run.
    """
    return (
        "# Auto-lock Ubuntu sessions when Flipper Zero is unplugged (managed by Flipper Login)\n"
        f'ACTION=="remove", SUBSYSTEM=="usb", ENV{{DEVTYPE}}=="usb_device", ENV{{PRODUCT}}=="483/574[01]/*", '
        f'RUN+="/usr/bin/systemd-run --no-block --collect /usr/bin/python3 {script_path}"\n'
    )


def polkit_hidraw_dropin_content() -> str:
    """Systemd drop-in granting polkit-agent-helper@.service access to FIDO U2F hidraw devices.

    On Ubuntu 26.04+ (polkit >= 126), socket-activated polkit-agent-helper@.service
    sets PrivateDevices=yes, PrivateNetwork=yes, DevicePolicy=strict, DeviceAllow=/dev/null rw,
    and RestrictAddressFamilies=AF_UNIX — hiding /dev/hidraw*, /dev/urandom, and udev netlink
    from libfido2 / pam_u2f.so.
    """
    return (
        "# Allow polkit-agent-helper to access FIDO U2F hidraw devices for pam_u2f (managed by Flipper Login)\n"
        "[Service]\n"
        "PrivateDevices=no\n"
        "PrivateNetwork=no\n"
        "DevicePolicy=auto\n"
        "DeviceAllow=\n"
        "DeviceAllow=/dev/null rw\n"
        "DeviceAllow=/dev/urandom r\n"
        "DeviceAllow=char-hidraw rw\n"
        "RestrictAddressFamilies=AF_UNIX AF_NETLINK\n"
    )


def configure_polkit_hidraw_dropin(
    enabled: bool,
    dropin_path: Path = Path(POLKIT_HELPER_DROPIN_PATH),
    unit_path: Path = Path(POLKIT_HELPER_UNIT_PATH),
) -> bool:
    """Install or remove the systemd drop-in for socket-activated polkit-agent-helper."""
    if enabled:
        if not unit_path.is_file():
            return False
        _atomic_write_text(dropin_path, polkit_hidraw_dropin_content(), mode=0o644, dir_mode=0o755)
        return True

    dropin_path.unlink(missing_ok=True)
    try:
        if dropin_path.parent.is_dir() and not any(dropin_path.parent.iterdir()):
            dropin_path.parent.rmdir()
    except OSError:
        pass
    return False


def polkit_needs_hidraw_dropin(
    polkit_enabled: bool,
    dropin_path: Path = Path(POLKIT_HELPER_DROPIN_PATH),
    unit_path: Path = Path(POLKIT_HELPER_UNIT_PATH),
) -> bool:
    """Return True if polkit-1 PAM is enabled without an up-to-date hidraw drop-in."""
    if not polkit_enabled or not unit_path.is_file():
        return False
    if not dropin_path.is_file():
        return True
    try:
        text = dropin_path.read_text(encoding="utf-8")
    except OSError:
        return True
    required_directives = (
        "PrivateDevices=no",
        "PrivateNetwork=no",
        "DevicePolicy=auto",
        "DeviceAllow=/dev/urandom r",
        "DeviceAllow=char-hidraw rw",
    )
    return not all(d in text for d in required_directives)


def configure_unplug_lock_rule(
    enabled: bool,
    script_path: Path,
    rule_path: Path = Path(UNPLUG_LOCK_UDEV_RULE_PATH),
) -> bool:
    """Install or remove the udev rule that locks Ubuntu on Flipper Zero unplug."""
    if enabled:
        _atomic_write_text(rule_path, unplug_lock_udev_rule_content(script_path), mode=0o644)
        return True
    rule_path.unlink(missing_ok=True)
    return False


def is_unplug_lock_enabled(rule_path: Path = Path(UNPLUG_LOCK_UDEV_RULE_PATH)) -> bool:
    return rule_path.is_file()


def list_backups(backup_dir: Path = Path(BACKUP_DIR)) -> List[dict]:
    if not backup_dir.is_dir():
        return []
    items = []
    for p in sorted(backup_dir.iterdir(), reverse=True):
        if p.is_file():
            stat = p.stat()
            items.append(
                {
                    "name": p.name,
                    "path": str(p),
                    "size": stat.st_size,
                    "mtime": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).strftime(
                        "%Y-%m-%d %H:%M UTC"
                    ),
                }
            )
    return items


def serialize_service_state(state: ServiceState) -> dict:
    d = asdict(state)
    d["mode"] = state.mode.value if state.mode else None
    return d
