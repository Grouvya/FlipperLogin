"""Unit tests for Flipper Zero USB & FIDO U2F HID sysfs detection."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from flipper_login.usb_monitor import (
    FIDO_USAGE_PAGE_SEQ,
    DeviceMode,
    detect_flipper,
    has_fido_usage_page,
)


class TestUsbMonitor(unittest.TestCase):
    def test_fido_usage_page_detection(self) -> None:
        self.assertTrue(has_fido_usage_page(b"\x00" + FIDO_USAGE_PAGE_SEQ + b"\x09\x01"))
        self.assertFalse(has_fido_usage_page(b"\x05\x01\x09\x06\xa1\x01"))

    def test_detect_disconnected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            st = detect_flipper(
                hidraw_root=root / "hidraw",
                usb_root=root / "usb",
                dev_root=root / "dev",
            )
            self.assertEqual(st.mode, DeviceMode.DISCONNECTED)
            self.assertFalse(st.is_u2f_ready)

    def test_detect_flipper_normal_usb_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            usb_dev = root / "usb" / "1-3"
            usb_dev.mkdir(parents=True)
            (usb_dev / "idVendor").write_text("0483\n")
            (usb_dev / "idProduct").write_text("5740\n")
            (usb_dev / "manufacturer").write_text("Flipper Devices Inc.\n")
            (usb_dev / "product").write_text("Flipper Ofinilet\n")
            (usb_dev / "serial").write_text("flip_Ofinilet\n")

            st = detect_flipper(
                hidraw_root=root / "hidraw",
                usb_root=root / "usb",
                dev_root=root / "dev",
            )
            self.assertEqual(st.mode, DeviceMode.NORMAL_USB)
            self.assertEqual(st.display_name, "Flipper Ofinilet")
            self.assertFalse(st.is_u2f_ready)

    def test_detect_flipper_u2f_ready_via_hidraw(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Simulate sysfs USB device hierarchy with a hidraw symlink
            usb_dev = root / "sys_usb" / "1-3"
            hid_dev = usb_dev / "1-3:1.0" / "0003:0483:5741.0001"
            hid_dev.mkdir(parents=True)
            (usb_dev / "idVendor").write_text("0483\n")
            (usb_dev / "idProduct").write_text("5741\n")
            (usb_dev / "manufacturer").write_text("Flipper Devices Inc.\n")
            (usb_dev / "product").write_text("Flipper Ofinilet\n")
            (usb_dev / "serial").write_text("flip_Ofinilet\n")
            (hid_dev / "report_descriptor").write_bytes(FIDO_USAGE_PAGE_SEQ + b"\x09\x01")

            hidraw_entry = root / "hidraw" / "hidraw7"
            hidraw_entry.mkdir(parents=True)
            (hidraw_entry / "device").symlink_to(hid_dev)

            dev_dir = root / "dev"
            dev_dir.mkdir()
            (dev_dir / "hidraw7").write_text("")

            st = detect_flipper(
                hidraw_root=root / "hidraw",
                usb_root=root / "usb",
                dev_root=dev_dir,
            )
            self.assertEqual(st.mode, DeviceMode.U2F_READY)
            self.assertTrue(st.is_u2f_ready)
            self.assertEqual(st.display_name, "Flipper Ofinilet")
            self.assertTrue(st.hidraw_accessible)
            self.assertEqual(st.hidraw_path, str(dev_dir / "hidraw7"))


if __name__ == "__main__":
    unittest.main()
