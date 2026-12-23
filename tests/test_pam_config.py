"""Unit tests for PAM parsing, Standalone Flipper-Only mode, unplug auto-lock, backups, and u2f_keys."""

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
    configure_polkit_hidraw_dropin,
    configure_unplug_lock_rule,
    format_u2f_keys,
    format_unplug_prompt,
    inspect_pam_content,
    inspect_service_state,
    is_unplug_lock_enabled,
    load_user_keys,
    parse_pamu2fcfg_output,
    parse_u2f_keys,
    polkit_needs_hidraw_dropin,
    remove_user_key,
    restore_all_pam_services,
    sanitize_pam_label,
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
    def test_sanitize_pam_label_and_prompt(self) -> None:
        self.assertEqual(sanitize_pam_label('Flipper [Ofinilet]\n"test"'), "Flipper Ofinilet test")
        self.assertEqual(sanitize_pam_label("   "), "Flipper Zero")
        self.assertIn("Plug in Flipper Ofinilet to unlock", format_unplug_prompt("Flipper Ofinilet"))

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

            parsed = parse_u2f_keys(authfile.read_text(encoding="utf-8"))
            self.assertEqual(len(parsed["alice"]), 2)
            self.assertIn(
                "alice:H1,K1,es256,+presence:H2,K2,es256,+presence",
                format_u2f_keys(parsed),
            )

            self.assertTrue(
                remove_user_key("alice", k1.key_id, authfile_path=authfile, metadata_path=meta)
            )
            keys_after = load_user_keys("alice", authfile_path=authfile, metadata_path=meta)
            self.assertEqual(len(keys_after), 1)
            self.assertEqual(keys_after[0].key_id, k2.key_id)

    def test_standalone_mode_blocks_password_fallback_and_names_flipper(self) -> None:
        updated = apply_pam_block_to_content(
            SAMPLE_GDM_PASSWORD,
            enabled=True,
            mode=AuthMode.STANDALONE,
            device_name="Flipper Ofinilet",
        )
        lines = updated.splitlines()
        u2f_indices = [i for i, ln in enumerate(lines) if "pam_u2f.so" in ln]
        inc_idx = next(i for i, ln in enumerate(lines) if ln.strip() == "@include common-auth")
        self.assertEqual(len(u2f_indices), 2)
        self.assertLess(u2f_indices[-1], inc_idx)

        line1 = lines[u2f_indices[0]]
        line2 = lines[u2f_indices[1]]
        # Security: NEVER use nouserok in standalone mode
        self.assertNotIn("nouserok", line1)
        self.assertNotIn("nouserok", line2)
        # Line 1: instant unlock if plugged in, ignore on missing/unknown
        self.assertIn("[success=done user_unknown=ignore default=ignore]", line1)
        self.assertIn("authpending_file=", line1)
        self.assertIn("Press OK on Flipper Ofinilet...", line1)
        # Line 2: interactive prompt naming the Flipper + default=die (no password fallback!)
        self.assertIn("[success=done user_unknown=ignore default=die]", line2)
        self.assertIn("interactive [prompt=Plug in Flipper Ofinilet to unlock", line2)

        # Polkit-specific prompt tells user to type any key before Enter (GNOME Shell polkitAgent.js quirk)
        polkit_updated = apply_pam_block_to_content(
            SAMPLE_POLKIT_VENDOR,
            enabled=True,
            mode=AuthMode.STANDALONE,
            device_name="Flipper Ofinilet",
            service_id="polkit-1",
        )
        self.assertIn("type any key and press Enter", polkit_updated)

        self.assertEqual(inspect_pam_content(updated), (True, AuthMode.STANDALONE))

        # Idempotent re-apply
        self.assertEqual(
            updated,
            apply_pam_block_to_content(
                updated,
                enabled=True,
                mode=AuthMode.STANDALONE,
                device_name="Flipper Ofinilet",
            ),
        )

    def test_sufficient_and_required_modes_and_nouserok_safety(self) -> None:
        updated = apply_pam_block_to_content(
            SAMPLE_GDM_PASSWORD,
            enabled=True,
            mode=AuthMode.SUFFICIENT,
            device_name="Flipper Ofinilet",
        )
        lines = updated.splitlines()
        u2f_idx = next(i for i, ln in enumerate(lines) if "pam_u2f.so" in ln)
        inc_idx = next(i for i, ln in enumerate(lines) if ln.strip() == "@include common-auth")
        self.assertLess(u2f_idx, inc_idx)
        self.assertIn("auth sufficient pam_u2f.so", lines[u2f_idx])
        # Security: nouserok MUST NOT be present with sufficient!
        self.assertNotIn("nouserok", lines[u2f_idx])
        self.assertEqual(inspect_pam_content(updated), (True, AuthMode.SUFFICIENT))

        # Switching to REQUIRED places AFTER @include common-auth and keeps nouserok
        req = apply_pam_block_to_content(
            updated,
            enabled=True,
            mode=AuthMode.REQUIRED,
            device_name="Flipper Ofinilet",
        )
        req_lines = req.splitlines()
        req_u2f_idx = next(i for i, ln in enumerate(req_lines) if "pam_u2f.so" in ln)
        req_inc_idx = next(
            i for i, ln in enumerate(req_lines) if ln.strip() == "@include common-auth"
        )
        self.assertGreater(req_u2f_idx, req_inc_idx)
        self.assertIn("nouserok", req_lines[req_u2f_idx])
        self.assertEqual(inspect_pam_content(req), (True, AuthMode.REQUIRED))

        # Disabling restores exact original file
        cleaned, was_present = strip_managed_block(req)
        self.assertTrue(was_present)
        self.assertEqual(cleaned, SAMPLE_GDM_PASSWORD)

    def test_refuses_to_edit_pam_without_common_auth(self) -> None:
        with self.assertRaises(ValueError):
            apply_pam_block_to_content("#%PAM-1.0\nauth required pam_deny.so\n", enabled=True)

    def test_configure_pam_guardrails_unplug_lock_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            etc_pam = root / "etc_pam"
            vendor_pam = root / "vendor_pam"
            backups = root / "backups"
            authfile = root / "u2f_keys"
            meta = root / "metadata.json"
            unplug_rule = root / "71-flipper-lock.rules"

            etc_pam.mkdir()
            vendor_pam.mkdir()
            (etc_pam / "gdm-password").write_text(SAMPLE_GDM_PASSWORD, encoding="utf-8")
            (vendor_pam / "polkit-1").write_text(SAMPLE_POLKIT_VENDOR, encoding="utf-8")

            # Guardrail: must refuse enabling if no keys are registered!
            with self.assertRaises(RuntimeError):
                configure_pam_service(
                    "gdm-password",
                    enabled=True,
                    mode=AuthMode.STANDALONE,
                    authfile_path=authfile,
                    metadata_path=meta,
                    backup_dir=backups,
                    pam_etc_dir=etc_pam,
                    pam_vendor_dir=vendor_pam,
                )

            add_user_key(
                "alice",
                "H1,K1,es256,+presence",
                "Flipper Ofinilet",
                authfile_path=authfile,
                metadata_path=meta,
            )

            st_gdm = configure_pam_service(
                "gdm-password",
                enabled=True,
                mode=AuthMode.STANDALONE,
                authfile_path=authfile,
                metadata_path=meta,
                backup_dir=backups,
                pam_etc_dir=etc_pam,
                pam_vendor_dir=vendor_pam,
            )
            self.assertTrue(st_gdm.enabled)
            self.assertEqual(st_gdm.mode, AuthMode.STANDALONE)
            self.assertIn(
                "Plug in Flipper Ofinilet to unlock",
                (etc_pam / "gdm-password").read_text(encoding="utf-8"),
            )

            st_polkit = configure_pam_service(
                "polkit-1",
                enabled=True,
                mode=AuthMode.STANDALONE,
                authfile_path=authfile,
                metadata_path=meta,
                backup_dir=backups,
                pam_etc_dir=etc_pam,
                pam_vendor_dir=vendor_pam,
            )
            self.assertTrue(st_polkit.enabled)

            # Enable unplug auto-lock udev rule (uses --collect, no fixed --unit collision)
            configure_unplug_lock_rule(
                enabled=True,
                script_path=Path("/usr/lib/flipper-login/flipper_login/unplug_lock.py"),
                rule_path=unplug_rule,
            )
            self.assertTrue(is_unplug_lock_enabled(unplug_rule))
            rule_text = unplug_rule.read_text(encoding="utf-8")
            self.assertIn('ENV{PRODUCT}=="483/574[01]/*"', rule_text)
            self.assertIn("--collect", rule_text)
            self.assertNotIn("--unit=", rule_text)

            # Verify Polkit systemd hidraw drop-in lifecycle (including outdated drop-in detection!)
            polkit_unit = root / "polkit-agent-helper@.service"
            polkit_unit.write_text("[Service]\nPrivateDevices=yes\n", encoding="utf-8")
            polkit_dropin = root / "polkit-agent-helper@.service.d" / "flipper-login.conf"
            self.assertTrue(
                polkit_needs_hidraw_dropin(True, dropin_path=polkit_dropin, unit_path=polkit_unit)
            )
            # Outdated v1.1.1 drop-in (missing PrivateNetwork=no / DevicePolicy=auto / urandom) must flag True!
            polkit_dropin.parent.mkdir(parents=True, exist_ok=True)
            polkit_dropin.write_text("[Service]\nPrivateDevices=no\n", encoding="utf-8")
            self.assertTrue(
                polkit_needs_hidraw_dropin(True, dropin_path=polkit_dropin, unit_path=polkit_unit)
            )
            self.assertTrue(
                configure_polkit_hidraw_dropin(
                    True, dropin_path=polkit_dropin, unit_path=polkit_unit
                )
            )
            self.assertFalse(
                polkit_needs_hidraw_dropin(True, dropin_path=polkit_dropin, unit_path=polkit_unit)
            )
            dropin_text = polkit_dropin.read_text(encoding="utf-8")
            self.assertIn("PrivateDevices=no", dropin_text)
            self.assertIn("PrivateNetwork=no", dropin_text)
            self.assertIn("DevicePolicy=auto", dropin_text)
            self.assertIn("DeviceAllow=/dev/urandom r", dropin_text)
            self.assertIn("DeviceAllow=char-hidraw rw", dropin_text)
            self.assertIn("AF_NETLINK", dropin_text)

            # Restore all cleans PAM files, unplug auto-lock rule, AND Polkit drop-in
            restored = restore_all_pam_services(
                metadata_path=meta,
                backup_dir=backups,
                pam_etc_dir=etc_pam,
                pam_vendor_dir=vendor_pam,
                unplug_rule_path=unplug_rule,
                polkit_dropin_path=polkit_dropin,
            )
            self.assertEqual(set(restored), {"gdm-password", "polkit-1"})
            self.assertEqual(
                (etc_pam / "gdm-password").read_text(encoding="utf-8"),
                SAMPLE_GDM_PASSWORD,
            )
            self.assertFalse((etc_pam / "polkit-1").exists())
            self.assertFalse(is_unplug_lock_enabled(unplug_rule))
            self.assertFalse(polkit_dropin.exists())

            st_polkit_after = inspect_service_state(
                PAM_SERVICES_BY_ID["polkit-1"],
                pam_etc_dir=etc_pam,
                pam_vendor_dir=vendor_pam,
            )
            self.assertTrue(st_polkit_after.available)
            self.assertFalse(st_polkit_after.enabled)


if __name__ == "__main__":
    unittest.main()
