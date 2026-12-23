"""Unit tests for PAM parsing, editing, lockout safety checks, backups, and u2f_keys."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from flipper_login.pam_config import (
    PAM_SERVICES_BY_ID,
    AuthMode,
    add_user_key,
    apply_pam_block_to_content,
    configure_pam_service,
    format_u2f_keys,
    inspect_pam_content,
    inspect_service_state,
    load_user_keys,
    parse_pamu2fcfg_output,
    parse_u2f_keys,
    remove_user_key,
    restore_all_pam_services,
    strip_managed_block,
)

SAMPLE_GDM_PASSWORD = """#%PAM-1.0
auth    requisite       pam_nologin.so
auth\trequired\tpam_succeed_if.so user != root quiet_success
@include common-auth
auth    optional        pam_gnome_keyring.so
@include common-account
@include common-session
@include common-password
"""

SAMPLE_POLKIT_VENDOR = """#%PAM-1.0

@include common-auth
@include common-account
@include common-password
session       required   pam_env.so readenv=1 user_readenv=0
@include common-session-noninteractive
"""


class TestPamConfig(unittest.TestCase):
    def test_parse_pamu2fcfg_output_formats(self) -> None:
        tok = parse_pamu2fcfg_output(
            "alice:Handle1234,PubKey5678,es256,+presence\n", expected_user="alice"
        )
        self.assertEqual(tok, "Handle1234,PubKey5678,es256,+presence")

        tok_nouser = parse_pamu2fcfg_output(
            ":Handle999,PubKey888,es256,+presence\n", expected_user="alice"
        )
        self.assertEqual(tok_nouser, "Handle999,PubKey888,es256,+presence")

        with self.assertRaises(ValueError):
            parse_pamu2fcfg_output("bob:Handle,Key,es256,+presence", expected_user="alice")

    def test_u2f_keys_roundtrip_and_multi_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            authfile = Path(tmp) / "u2f_keys"
            meta = Path(tmp) / "metadata.json"

            k1 = add_user_key(
                "alice",
                "H1,K1,es256,+presence",
                "Flipper Main",
                authfile_path=authfile,
                metadata_path=meta,
            )
            k2 = add_user_key(
                "alice",
                "H2,K2,es256,+presence",
                "Flipper Backup",
                authfile_path=authfile,
                metadata_path=meta,
            )

            keys = load_user_keys("alice", authfile_path=authfile, metadata_path=meta)
            self.assertEqual(len(keys), 2)
            self.assertEqual([k.label for k in keys], ["Flipper Main", "Flipper Backup"])

            # Verify authfile single-line colon format for pam_u2f
            parsed = parse_u2f_keys(authfile.read_text(encoding="utf-8"))
            self.assertEqual(len(parsed["alice"]), 2)
            self.assertIn("alice:H1,K1,es256,+presence:H2,K2,es256,+presence", format_u2f_keys(parsed))

            # Remove first key
            self.assertTrue(
                remove_user_key("alice", k1.key_id, authfile_path=authfile, metadata_path=meta)
            )
            keys_after = load_user_keys("alice", authfile_path=authfile, metadata_path=meta)
            self.assertEqual(len(keys_after), 1)
            self.assertEqual(keys_after[0].key_id, k2.key_id)

    def test_sufficient_places_before_common_auth_and_is_idempotent(self) -> None:
        updated = apply_pam_block_to_content(
            SAMPLE_GDM_PASSWORD, enabled=True, mode=AuthMode.SUFFICIENT
        )
        lines = updated.splitlines()
        u2f_idx = next(i for i, ln in enumerate(lines) if "pam_u2f.so" in ln)
        inc_idx = next(i for i, ln in enumerate(lines) if ln.strip() == "@include common-auth")
        self.assertLess(u2f_idx, inc_idx)
        self.assertIn("auth sufficient pam_u2f.so", lines[u2f_idx])
        self.assertIn("nouserok", lines[u2f_idx])

        enabled, mode = inspect_pam_content(updated)
        self.assertTrue(enabled)
        self.assertEqual(mode, AuthMode.SUFFICIENT)

        # Idempotent re-apply
        updated_again = apply_pam_block_to_content(
            updated, enabled=True, mode=AuthMode.SUFFICIENT
        )
        self.assertEqual(updated, updated_again)

        # Switching to REQUIRED places AFTER @include common-auth
        req = apply_pam_block_to_content(updated, enabled=True, mode=AuthMode.REQUIRED)
        req_lines = req.splitlines()
        req_u2f_idx = next(i for i, ln in enumerate(req_lines) if "pam_u2f.so" in ln)
        req_inc_idx = next(
            i for i, ln in enumerate(req_lines) if ln.strip() == "@include common-auth"
        )
        self.assertGreater(req_u2f_idx, req_inc_idx)
        self.assertEqual(inspect_pam_content(req), (True, AuthMode.REQUIRED))

        # Disabling restores exact original file
        cleaned, was_present = strip_managed_block(req)
        self.assertTrue(was_present)
        self.assertEqual(cleaned, SAMPLE_GDM_PASSWORD)

    def test_refuses_to_edit_pam_without_common_auth(self) -> None:
        with self.assertRaises(ValueError):
            apply_pam_block_to_content("#%PAM-1.0\nauth required pam_deny.so\n", enabled=True)

    def test_configure_pam_guardrails_backups_and_vendor_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            etc_pam = root / "etc_pam"
            vendor_pam = root / "vendor_pam"
            backups = root / "backups"
            authfile = root / "u2f_keys"
            meta = root / "metadata.json"

            etc_pam.mkdir()
            vendor_pam.mkdir()
            (etc_pam / "gdm-password").write_text(SAMPLE_GDM_PASSWORD, encoding="utf-8")
            (vendor_pam / "polkit-1").write_text(SAMPLE_POLKIT_VENDOR, encoding="utf-8")

            # Guardrail: must refuse enabling if no keys are registered!
            with self.assertRaises(RuntimeError):
                configure_pam_service(
                    "gdm-password",
                    enabled=True,
                    mode=AuthMode.SUFFICIENT,
                    authfile_path=authfile,
                    metadata_path=meta,
                    backup_dir=backups,
                    pam_etc_dir=etc_pam,
                    pam_vendor_dir=vendor_pam,
                )

            # Register a key
            add_user_key(
                "alice",
                "H1,K1,es256,+presence",
                "Flipper Ofinilet",
                authfile_path=authfile,
                metadata_path=meta,
            )

            # Enable gdm-password + polkit-1 (polkit-1 comes from vendor_pam)
            st_gdm = configure_pam_service(
                "gdm-password",
                enabled=True,
                mode=AuthMode.SUFFICIENT,
                authfile_path=authfile,
                metadata_path=meta,
                backup_dir=backups,
                pam_etc_dir=etc_pam,
                pam_vendor_dir=vendor_pam,
            )
            self.assertTrue(st_gdm.enabled)
            self.assertEqual(st_gdm.mode, AuthMode.SUFFICIENT)
            self.assertTrue((backups / "gdm-password.original").is_file())

            st_polkit = configure_pam_service(
                "polkit-1",
                enabled=True,
                mode=AuthMode.SUFFICIENT,
                authfile_path=authfile,
                metadata_path=meta,
                backup_dir=backups,
                pam_etc_dir=etc_pam,
                pam_vendor_dir=vendor_pam,
            )
            self.assertTrue(st_polkit.enabled)
            self.assertTrue((etc_pam / "polkit-1").is_file())

            # Restore all cleans gdm-password back to exact original and deletes created polkit-1 override
            restored = restore_all_pam_services(
                metadata_path=meta,
                backup_dir=backups,
                pam_etc_dir=etc_pam,
                pam_vendor_dir=vendor_pam,
            )
            self.assertEqual(set(restored), {"gdm-password", "polkit-1"})
            self.assertEqual(
                (etc_pam / "gdm-password").read_text(encoding="utf-8"),
                SAMPLE_GDM_PASSWORD,
            )
            self.assertFalse((etc_pam / "polkit-1").exists())

            st_polkit_after = inspect_service_state(
                PAM_SERVICES_BY_ID["polkit-1"],
                pam_etc_dir=etc_pam,
                pam_vendor_dir=vendor_pam,
            )
            self.assertTrue(st_polkit_after.available)
            self.assertFalse(st_polkit_after.enabled)


if __name__ == "__main__":
    unittest.main()
