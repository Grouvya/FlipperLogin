"""Live USB & FIDO U2F HID detector for Flipper Zero (sysfs-based, zero subprocesses)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Iterable, Optional

# Standard Flipper Zero USB IDs
FLIPPER_VID = "0483"
FLIPPER_CDC_PID = "5740"  # Normal USB mode (Virtual COM Port / CLI)
FLIPPER_U2F_PID = "5741"  # Built-in U2F app mode (FIDO HID)
FLIPPER_DFU_PID = "df11"  # Firmware update (DFU) mode

# FIDO U2F HID Usage Page (0xF1D0) in HID Report Descriptor:
# Usage Page (2-byte item 0x06, little-endian 0xD0 0xF1)
FIDO_USAGE_PAGE_SEQ = bytes([0x06, 0xD0, 0xF1])


class DeviceMode(str, Enum):
    DISCONNECTED = "disconnected"
    NORMAL_USB = "normal_usb"
    U2F_READY = "u2f_ready"
    OTHER_FIDO_READY = "other_fido_ready"
    DFU = "dfu"


@dataclass(frozen=True)
class FlipperStatus:
    mode: DeviceMode
    vendor_id: str = ""
    product_id: str = ""
    manufacturer: str = ""
    product: str = ""
    serial: str = ""
    hidraw_path: str = ""
    hidraw_accessible: bool = False

    @property
    def display_name(self) -> str:
        """Friendly device name, e.g. 'Flipper Ofinilet' or 'Flipper Zero'."""
        if self.product:
            return self.product.strip()
        if self.serial:
            clean = self.serial.removeprefix("flip_")
            return f"Flipper {clean}" if clean else "Flipper Zero"
        if self.mode == DeviceMode.OTHER_FIDO_READY:
            return "FIDO U2F Security Key"
        return "Flipper Zero"

    @property
    def is_u2f_ready(self) -> bool:
        return self.mode in (DeviceMode.U2F_READY, DeviceMode.OTHER_FIDO_READY)


def _read_sysfs_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def _read_sysfs_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        return b""


def has_fido_usage_page(report_descriptor: bytes) -> bool:
    """Return True if a raw HID report descriptor advertises FIDO Alliance Usage Page 0xF1D0."""
    return FIDO_USAGE_PAGE_SEQ in report_descriptor


def _is_flipper_identity(vid: str, manufacturer: str, product: str, serial: str) -> bool:
    mfr_l = manufacturer.lower()
    prod_l = product.lower()
    ser_l = serial.lower()
    if "flipper" in mfr_l or "flipper" in prod_l or ser_l.startswith("flip_"):
        return True
    return False


def _find_usb_ancestor(device_path: Path) -> Optional[Path]:
    """Walk up a sysfs device path to find the parent USB device directory containing idVendor."""
    try:
        current = device_path.resolve()
    except OSError:
        return None
    for _ in range(10):
        if (current / "idVendor").is_file() and (current / "idProduct").is_file():
            return current
        if current.parent == current:
            break
        current = current.parent
    return None


def _check_hidraw_rw(dev_path: Path) -> bool:
    """Return True if the current user can open the hidraw node for read+write."""
    import os

    return os.access(dev_path, os.R_OK | os.W_OK)


def scan_hidraw_fido_devices(
    hidraw_root: Path = Path("/sys/class/hidraw"),
    dev_root: Path = Path("/dev"),
) -> list[FlipperStatus]:
    """Scan /sys/class/hidraw for FIDO U2F devices (prioritizing Flipper Zero)."""
    results: list[FlipperStatus] = []
    if not hidraw_root.is_dir():
        return results

    for entry in sorted(hidraw_root.iterdir()):
        dev_dir = entry / "device"
        descriptor = _read_sysfs_bytes(dev_dir / "report_descriptor")
        usb_dir = _find_usb_ancestor(dev_dir)
        vid = _read_sysfs_text(usb_dir / "idVendor").lower() if usb_dir else ""
        pid = _read_sysfs_text(usb_dir / "idProduct").lower() if usb_dir else ""
        mfr = _read_sysfs_text(usb_dir / "manufacturer") if usb_dir else ""
        prod = _read_sysfs_text(usb_dir / "product") if usb_dir else ""
        ser = _read_sysfs_text(usb_dir / "serial") if usb_dir else ""

        is_fido = has_fido_usage_page(descriptor)
        is_flipper = _is_flipper_identity(vid, mfr, prod, ser) or (
            vid == FLIPPER_VID and pid == FLIPPER_U2F_PID
        )

        if not (is_fido or (vid == FLIPPER_VID and pid == FLIPPER_U2F_PID)):
            continue

        dev_node = dev_root / entry.name
        accessible = _check_hidraw_rw(dev_node) if dev_node.exists() else False
        mode = DeviceMode.U2F_READY if is_flipper else DeviceMode.OTHER_FIDO_READY
        results.append(
            FlipperStatus(
                mode=mode,
                vendor_id=vid,
                product_id=pid,
                manufacturer=mfr,
                product=prod or ("Flipper Zero U2F" if is_flipper else "FIDO U2F Key"),
                serial=ser,
                hidraw_path=str(dev_node),
                hidraw_accessible=accessible,
            )
        )

    return results


def scan_usb_flipper_devices(
    usb_root: Path = Path("/sys/bus/usb/devices"),
) -> list[FlipperStatus]:
    """Scan /sys/bus/usb/devices for connected Flipper Zero devices in any USB mode."""
    results: list[FlipperStatus] = []
    if not usb_root.is_dir():
        return results

    for entry in sorted(usb_root.iterdir()):
        vid_file = entry / "idVendor"
        pid_file = entry / "idProduct"
        if not (vid_file.is_file() and pid_file.is_file()):
            continue

        vid = _read_sysfs_text(vid_file).lower()
        pid = _read_sysfs_text(pid_file).lower()
        mfr = _read_sysfs_text(entry / "manufacturer")
        prod = _read_sysfs_text(entry / "product")
        ser = _read_sysfs_text(entry / "serial")

        is_flipper = _is_flipper_identity(vid, mfr, prod, ser) or (
            vid == FLIPPER_VID and pid in (FLIPPER_U2F_PID,)
        )
        if not is_flipper:
            continue

        if pid == FLIPPER_U2F_PID:
            mode = DeviceMode.U2F_READY
        elif pid == FLIPPER_DFU_PID:
            mode = DeviceMode.DFU
        else:
            mode = DeviceMode.NORMAL_USB

        results.append(
            FlipperStatus(
                mode=mode,
                vendor_id=vid,
                product_id=pid,
                manufacturer=mfr,
                product=prod,
                serial=ser,
            )
        )

    return results


def detect_flipper(
    hidraw_root: Path = Path("/sys/class/hidraw"),
    usb_root: Path = Path("/sys/bus/usb/devices"),
    dev_root: Path = Path("/dev"),
) -> FlipperStatus:
    """Detect the highest-priority Flipper Zero / FIDO U2F state on this machine.

    Priority:
      1. Flipper Zero in U2F mode (ready to authenticate/register)
      2. Flipper Zero in normal USB / DFU mode (guide user to open Apps -> USB -> U2F)
      3. Another FIDO U2F security key (still compatible)
      4. Disconnected
    """
    fido_devices = scan_hidraw_fido_devices(hidraw_root=hidraw_root, dev_root=dev_root)
    for dev in fido_devices:
        if dev.mode == DeviceMode.U2F_READY:
            return dev

    usb_devices = scan_usb_flipper_devices(usb_root=usb_root)
    for dev in usb_devices:
        if dev.mode == DeviceMode.U2F_READY:
            return dev
    for dev in usb_devices:
        if dev.mode in (DeviceMode.NORMAL_USB, DeviceMode.DFU):
            return dev

    for dev in fido_devices:
        if dev.mode == DeviceMode.OTHER_FIDO_READY:
            return dev

    return FlipperStatus(mode=DeviceMode.DISCONNECTED)


def list_all_u2f_devices(
    hidraw_root: Path = Path("/sys/class/hidraw"),
    dev_root: Path = Path("/dev"),
) -> Iterable[FlipperStatus]:
    return scan_hidraw_fido_devices(hidraw_root=hidraw_root, dev_root=dev_root)
