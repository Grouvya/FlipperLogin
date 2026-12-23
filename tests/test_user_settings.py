"""Unit tests for shared App <-> GNOME Extension user settings synchronization."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from flipper_login.user_settings import (
    UserSettings,
    load_user_settings,
    save_user_settings,
    settings_mtime_ns,
)


class TestUserSettings(unittest.TestCase):
    def test_defaults_and_normalization(self) -> None:
        s = UserSettings(theme="invalid", poll_interval=99).normalized()
        self.assertEqual(s.theme, "system")
        self.assertEqual(s.poll_interval, 10)

        s2 = UserSettings(theme="dark", poll_interval=0).normalized()
        self.assertEqual(s2.theme, "dark")
        self.assertEqual(s2.poll_interval, 1)

    def test_json_roundtrip_and_idempotent_save(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            self.assertEqual(settings_mtime_ns(path), 0)

            original = UserSettings(
                theme="dark",
                show_status_label=True,
                hide_when_disconnected=True,
                notify_on_change=False,
                session_unplug_lock=True,
                poll_interval=4,
            )
            saved = save_user_settings(original, path=path, sync_gsettings=False)
            self.assertEqual(saved, original)
            self.assertTrue(path.is_file())
            mtime1 = settings_mtime_ns(path)
            self.assertGreater(mtime1, 0)

            # Re-saving identical values must not rewrite the file (prevents sync loops)
            save_user_settings(original, path=path, sync_gsettings=False)
            self.assertEqual(settings_mtime_ns(path), mtime1)

            loaded = load_user_settings(path=path, sync_gsettings=False)
            self.assertEqual(loaded, original)

            # Verify JSON key names match the GNOME Shell extension schema mapping
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(
                set(raw.keys()),
                {
                    "theme",
                    "show_status_label",
                    "hide_when_disconnected",
                    "notify_on_change",
                    "session_unplug_lock",
                    "poll_interval",
                },
            )


if __name__ == "__main__":
    unittest.main()
