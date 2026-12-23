#!/usr/bin/env python3
"""Privileged CLI helper for Flipper Login (invoked via pkexec).

Keeps the GTK4 desktop UI unprivileged while performing tightly scoped root
operations:
  - install-deps: install libpam-u2f + pamu2fcfg and Flipper U2F udev rule
  - add-key:      save a registered U2F public key to /etc/flipper-login/u2f_keys
  - remove-key:   delete a registered U2F public key
  - register-key: run pamu2fcfg as root (fallback if hidraw uaccess isn't active yet)
  - apply-pam:    enable/disable Flipper Login on selected PAM services + unplug auto-lock
  - restore-all:  remove Flipper Login from all PAM services and unplug auto-lock safely
  - test-auth:    run a live cryptographic PAM authentication test via libpam.so.0
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import json
import os
import pwd
import subprocess
import sys
from pathlib import Path

# Allow direct execution via `pkexec /path/to/flipper_login/helper.py ...`
_PACKAGE_PARENT = str(Path(__file__).resolve().parent.parent)
if _PACKAGE_PARENT not in sys.path:
    sys.path.insert(0, _PACKAGE_PARENT)

from flipper_login import (
    AUTHFILE_PATH,
    PAM_U2F_APPID,
    PAM_U2F_ORIGIN,
)
from flipper_login.pam_config import (
    PAM_SERVICES,
    PAM_SERVICES_BY_ID,
    AuthMode,
    add_user_key,
    configure_pam_service,
    configure_polkit_hidraw_dropin,
    configure_unplug_lock_rule,
    format_cue_prompt,
    get_primary_device_name,
    inspect_service_state,
    install_udev_rule,
    is_unplug_lock_enabled,
    load_user_keys,
    parse_pamu2fcfg_output,
    remove_user_key,
    restore_all_pam_services,
    serialize_service_state,
)

UNPLUG_LOCK_SCRIPT = Path(__file__).resolve().parent / "unplug_lock.py"


def _require_root() -> None:
    if os.geteuid() != 0:
        raise PermissionError("This helper must be run with root privileges (via pkexec or sudo).")


def _validate_username(username: str) -> str:
    try:
        pwd.getpwnam(username)
    except KeyError as exc:
        raise ValueError(f"Unknown system user: {username}") from exc
    return username


def _reload_udev() -> None:
    subprocess.run(["udevadm", "control", "--reload-rules"], check=False)
    subprocess.run(["udevadm", "trigger", "--subsystem-match=hidraw"], check=False)


def _reload_systemd() -> None:
    subprocess.run(["systemctl", "daemon-reload"], check=False)


def cmd_install_deps(_args: argparse.Namespace) -> dict:
    _require_root()
    env = os.environ.copy()
    env["DEBIAN_FRONTEND"] = "noninteractive"

    update = subprocess.run(
        ["apt-get", "update"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if update.returncode != 0:
        raise RuntimeError(f"apt-get update failed:\n{update.stderr.strip()}")

    install = subprocess.run(
        ["apt-get", "install", "-y", "libpam-u2f", "pamu2fcfg"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if install.returncode != 0:
        raise RuntimeError(f"apt-get install failed:\n{install.stderr.strip()}")

    install_udev_rule()
    _reload_udev()
    return {"ok": True, "message": "Installed libpam-u2f, pamu2fcfg, and Flipper Zero udev rule."}


def cmd_install_udev(_args: argparse.Namespace) -> dict:
    _require_root()
    install_udev_rule()
    _reload_udev()
    return {"ok": True, "message": "Installed and reloaded Flipper Zero udev rule."}


def cmd_add_key(args: argparse.Namespace) -> dict:
    _require_root()
    username = _validate_username(args.user)
    record = add_user_key(username=username, raw_token=args.token, label=args.label)
    return {
        "ok": True,
        "key": {
            "key_id": record.key_id,
            "username": record.username,
            "label": record.label,
            "added_at": record.added_at,
        },
    }


def cmd_register_key(args: argparse.Namespace) -> dict:
    """Run pamu2fcfg and save the resulting key directly."""
    _require_root()
    username = _validate_username(args.user)
    proc = subprocess.run(
        [
            "pamu2fcfg",
            "-u",
            username,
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
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip() or "pamu2fcfg failed."
        raise RuntimeError(err)

    token = parse_pamu2fcfg_output(proc.stdout, expected_user=username)
    record = add_user_key(username=username, raw_token=token, label=args.label)
    return {
        "ok": True,
        "key": {
            "key_id": record.key_id,
            "username": record.username,
            "label": record.label,
            "added_at": record.added_at,
        },
    }


def cmd_remove_key(args: argparse.Namespace) -> dict:
    _require_root()
    username = _validate_username(args.user)
    removed = remove_user_key(username=username, key_id=args.key_id)
    remaining = load_user_keys(username)
    auto_disabled: list[str] = []
    if removed and not remaining:
        auto_disabled = restore_all_pam_services()
        _reload_udev()
        _reload_systemd()
    return {
        "ok": True,
        "removed": removed,
        "remaining_count": len(remaining),
        "auto_disabled_services": auto_disabled,
    }


def cmd_apply_pam(args: argparse.Namespace) -> dict:
    _require_root()
    mode = AuthMode(args.mode)
    payload = json.loads(args.services_json)
    if not isinstance(payload, dict):
        raise ValueError("services_json must be a JSON object mapping service_id -> bool.")

    device_name = args.device_name or get_primary_device_name()
    results = {}
    any_enabled = False
    for service_id, enabled in payload.items():
        if service_id not in PAM_SERVICES_BY_ID:
            raise ValueError(f"Unknown PAM service: {service_id}")
        state = configure_pam_service(
            service_id=service_id,
            enabled=bool(enabled),
            mode=mode,
            device_name=device_name,
        )
        if state.enabled:
            any_enabled = True
        results[service_id] = serialize_service_state(state)

    # Configure systemd drop-in for polkit-agent-helper@.service so pam_u2f can access /dev/hidraw*
    polkit_enabled = bool(results.get("polkit-1", {}).get("enabled"))
    polkit_dropin_active = configure_polkit_hidraw_dropin(enabled=polkit_enabled)
    _reload_systemd()

    # Only allow unplug auto-lock when at least one PAM service is enabled
    want_unplug_lock = bool(args.lock_on_unplug) and any_enabled
    configure_unplug_lock_rule(enabled=want_unplug_lock, script_path=UNPLUG_LOCK_SCRIPT)
    _reload_udev()

    return {
        "ok": True,
        "mode": mode.value,
        "device_name": device_name,
        "lock_on_unplug": want_unplug_lock,
        "polkit_dropin": polkit_dropin_active,
        "services": results,
    }


def cmd_fix_polkit(_args: argparse.Namespace) -> dict:
    """Install/refresh the polkit hidraw drop-in, fix /etc/flipper-login perms, and refresh active rules."""
    _require_root()
    config_dir = Path(AUTHFILE_PATH).parent
    if config_dir.is_dir():
        os.chmod(config_dir, 0o755)
    if Path(AUTHFILE_PATH).is_file():
        os.chmod(AUTHFILE_PATH, 0o644)

    installed = configure_polkit_hidraw_dropin(enabled=True)

    # Refresh any already-enabled PAM services (e.g. polkit-1 prompt & authpending_file=)
    refreshed: list[str] = []
    device_name = get_primary_device_name()
    for spec in PAM_SERVICES:
        st = inspect_service_state(spec)
        if st.enabled and st.mode:
            configure_pam_service(
                service_id=spec.service_id,
                enabled=True,
                mode=st.mode,
                device_name=device_name,
            )
            refreshed.append(spec.service_id)

    # Refresh unplug-lock udev rule to latest `--collect` syntax if currently enabled
    unplug_refreshed = False
    if is_unplug_lock_enabled():
        configure_unplug_lock_rule(enabled=True, script_path=UNPLUG_LOCK_SCRIPT)
        unplug_refreshed = True

    _reload_systemd()
    _reload_udev()
    return {
        "ok": True,
        "polkit_dropin": installed,
        "refreshed_services": refreshed,
        "unplug_rule_refreshed": unplug_refreshed,
        "message": (
            "Updated polkit-agent-helper drop-in, refreshed active PAM/udev rules, and reloaded systemd."
            if installed
            else "Refreshed active PAM/udev rules (polkit-agent-helper@.service not present)."
        ),
    }


def cmd_restore_all(_args: argparse.Namespace) -> dict:
    _require_root()
    restored = restore_all_pam_services()
    _reload_udev()
    _reload_systemd()
    return {"ok": True, "restored": restored}


def _run_libpam_u2f_test(username: str) -> tuple[bool, int, str, list[str]]:
    """Run a real PAM auth cycle against pam_u2f.so using a temporary test PAM service."""
    test_service_name = "flipper-login-test"
    test_pam_path = Path(f"/etc/pam.d/{test_service_name}")
    cue_prompt = format_cue_prompt(get_primary_device_name(username))
    pam_rule = (
        "#%PAM-1.0\n"
        f"auth required pam_u2f.so authfile={AUTHFILE_PATH} "
        f"origin={PAM_U2F_ORIGIN} appid={PAM_U2F_APPID} "
        f"cue [cue_prompt={cue_prompt}]\n"
    )

    messages: list[str] = []

    class PamMessage(ctypes.Structure):
        _fields_ = [("msg_style", ctypes.c_int), ("msg", ctypes.c_char_p)]

    class PamResponse(ctypes.Structure):
        _fields_ = [("resp", ctypes.c_char_p), ("resp_retcode", ctypes.c_int)]

    CONV_FUNC = ctypes.CFUNCTYPE(
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(ctypes.POINTER(PamMessage)),
        ctypes.POINTER(ctypes.POINTER(PamResponse)),
        ctypes.c_void_p,
    )

    class PamConv(ctypes.Structure):
        _fields_ = [("conv", CONV_FUNC), ("appdata_ptr", ctypes.c_void_p)]

    libpam_name = ctypes.util.find_library("pam") or "libpam.so.0"
    libpam = ctypes.CDLL(libpam_name)
    libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6")
    libc.calloc.restype = ctypes.c_void_p
    libc.calloc.argtypes = [ctypes.c_size_t, ctypes.c_size_t]

    libpam.pam_start.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.POINTER(PamConv),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    libpam.pam_start.restype = ctypes.c_int
    libpam.pam_authenticate.argtypes = [ctypes.c_void_p, ctypes.c_int]
    libpam.pam_authenticate.restype = ctypes.c_int
    libpam.pam_end.argtypes = [ctypes.c_void_p, ctypes.c_int]
    libpam.pam_end.restype = ctypes.c_int
    libpam.pam_strerror.argtypes = [ctypes.c_void_p, ctypes.c_int]
    libpam.pam_strerror.restype = ctypes.c_char_p

    @CONV_FUNC
    def conversation(num_msg, msg_ptr, resp_ptr, _appdata):
        responses = libc.calloc(num_msg, ctypes.sizeof(PamResponse))
        if not responses:
            return 5  # PAM_BUF_ERR
        resp_ptr[0] = ctypes.cast(responses, ctypes.POINTER(PamResponse))
        for i in range(num_msg):
            raw = msg_ptr[i].contents.msg
            if raw:
                messages.append(raw.decode("utf-8", errors="replace"))
        return 0  # PAM_SUCCESS

    test_pam_path.write_text(pam_rule, encoding="utf-8")
    os.chmod(test_pam_path, 0o644)
    handle = ctypes.c_void_p()
    try:
        conv = PamConv(conversation, None)
        rc = libpam.pam_start(
            test_service_name.encode("utf-8"),
            username.encode("utf-8"),
            ctypes.byref(conv),
            ctypes.byref(handle),
        )
        if rc != 0:
            err = libpam.pam_strerror(handle, rc).decode("utf-8", errors="replace")
            return False, rc, err, messages

        rc = libpam.pam_authenticate(handle, 0)
        err = libpam.pam_strerror(handle, rc).decode("utf-8", errors="replace")
        libpam.pam_end(handle, rc)
        return rc == 0, rc, err, messages
    finally:
        test_pam_path.unlink(missing_ok=True)


def cmd_test_auth(args: argparse.Namespace) -> dict:
    _require_root()
    username = _validate_username(args.user)
    if not load_user_keys(username):
        raise RuntimeError(f"No Flipper Zero U2F keys registered for user '{username}'.")
    success, rc, detail, messages = _run_libpam_u2f_test(username)
    return {
        "ok": success,
        "pam_code": rc,
        "detail": detail,
        "messages": messages,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Flipper Login privileged helper")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("install-deps", help="Install libpam-u2f, pamu2fcfg, and udev rule")
    sub.add_parser("install-udev", help="Install Flipper Zero U2F udev rule")

    p_add = sub.add_parser("add-key", help="Save a registered U2F key")
    p_add.add_argument("--user", required=True)
    p_add.add_argument("--token", required=True)
    p_add.add_argument("--label", required=True)

    p_reg = sub.add_parser("register-key", help="Register a Flipper Zero U2F key directly")
    p_reg.add_argument("--user", required=True)
    p_reg.add_argument("--label", required=True)

    p_rem = sub.add_parser("remove-key", help="Remove a registered U2F key")
    p_rem.add_argument("--user", required=True)
    p_rem.add_argument("--key-id", required=True)

    p_pam = sub.add_parser("apply-pam", help="Apply PAM service toggles and unplug auto-lock")
    p_pam.add_argument("--mode", choices=[m.value for m in AuthMode], required=True)
    p_pam.add_argument("--services-json", required=True)
    p_pam.add_argument("--device-name", default="")
    p_pam.add_argument("--lock-on-unplug", action="store_true", default=False)

    sub.add_parser("fix-polkit", help="Allow polkit-agent-helper@.service to access FIDO hidraw devices")
    sub.add_parser("restore-all", help="Remove Flipper Login from all PAM services")

    p_test = sub.add_parser("test-auth", help="Run a live cryptographic pam_u2f test")
    p_test.add_argument("--user", required=True)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    dispatch = {
        "install-deps": cmd_install_deps,
        "install-udev": cmd_install_udev,
        "add-key": cmd_add_key,
        "register-key": cmd_register_key,
        "remove-key": cmd_remove_key,
        "apply-pam": cmd_apply_pam,
        "fix-polkit": cmd_fix_polkit,
        "restore-all": cmd_restore_all,
        "test-auth": cmd_test_auth,
    }
    try:
        result = dispatch[args.command](args)
        print(json.dumps(result))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
