// Pure sysfs + PAM read-only detector for Flipper Login GNOME Shell extension.
// Runs entirely via GLib/Gio with zero subprocesses.

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

export const FLIPPER_VID = '0483';
export const FLIPPER_CDC_PID = '5740';
export const FLIPPER_U2F_PID = '5741';
export const FLIPPER_DFU_PID = 'df11';

export const DeviceMode = Object.freeze({
    DISCONNECTED: 'disconnected',
    NORMAL_USB: 'normal_usb',
    U2F_READY: 'u2f_ready',
    OTHER_FIDO_READY: 'other_fido_ready',
    DFU: 'dfu',
});

const PAM_SERVICES = [
    {id: 'gdm-password', label: 'Desktop Login (GDM)', etc: '/etc/pam.d/gdm-password', vendor: '/usr/lib/pam.d/gdm-password'},
    {id: 'sudo', label: 'sudo', etc: '/etc/pam.d/sudo', vendor: '/usr/lib/pam.d/sudo'},
    {id: 'polkit-1', label: 'Polkit', etc: '/etc/pam.d/polkit-1', vendor: '/usr/lib/pam.d/polkit-1'},
    {id: 'login', label: 'TTY Login', etc: '/etc/pam.d/login', vendor: '/usr/lib/pam.d/login'},
];

const TEXT_DECODER = new TextDecoder('utf-8');

function readTextFile(path) {
    try {
        const [ok, bytes] = GLib.file_get_contents(path);
        if (!ok || !bytes)
            return '';
        return TEXT_DECODER.decode(bytes).trim();
    } catch {
        return '';
    }
}

function readBytesFile(path) {
    try {
        const [ok, bytes] = GLib.file_get_contents(path);
        return ok && bytes ? bytes : null;
    } catch {
        return null;
    }
}

function listDirNames(dirPath) {
    const names = [];
    try {
        const dir = GLib.Dir.open(dirPath, 0);
        let name;
        while ((name = dir.read_name()) !== null)
            names.push(name);
        dir.close();
    } catch {
        return [];
    }
    names.sort();
    return names;
}

function hasFidoUsagePage(bytes) {
    if (!bytes || bytes.length < 3)
        return false;
    for (let i = 0; i <= bytes.length - 3; i++) {
        if (bytes[i] === 0x06 && bytes[i + 1] === 0xd0 && bytes[i + 2] === 0xf1)
            return true;
    }
    return false;
}

function isFlipperIdentity(vid, manufacturer, product, serial) {
    const m = (manufacturer || '').toLowerCase();
    const p = (product || '').toLowerCase();
    const s = (serial || '').toLowerCase();
    return m.includes('flipper') || p.includes('flipper') || s.startsWith('flip_');
}

function findUsbAncestor(deviceLinkPath) {
    try {
        const file = Gio.File.new_for_path(deviceLinkPath);
        const info = file.query_info('standard::symlink-target', Gio.FileQueryInfoFlags.NONE, null);
        let target = info.get_symlink_target();
        if (!target)
            return null;
        let current = target.startsWith('/')
            ? Gio.File.new_for_path(target)
            : file.get_parent().resolve_relative_path(target);

        for (let i = 0; i < 10 && current; i++) {
            const p = current.get_path();
            if (p &&
                GLib.file_test(`${p}/idVendor`, GLib.FileTest.IS_REGULAR) &&
                GLib.file_test(`${p}/idProduct`, GLib.FileTest.IS_REGULAR))
                return p;
            current = current.get_parent();
        }
    } catch {
        return null;
    }
    return null;
}

function buildDisplayName(mode, product, serial) {
    if (product && product.trim())
        return product.trim();
    if (serial && serial.trim()) {
        const clean = serial.trim().replace(/^flip_/, '');
        return clean ? `Flipper ${clean}` : 'Flipper Zero';
    }
    return mode === DeviceMode.OTHER_FIDO_READY ? 'FIDO U2F Security Key' : 'Flipper Zero';
}

export function detectFlipper() {
    // 1. Check hidraw FIDO U2F devices first
    const fidoDevices = [];
    for (const entry of listDirNames('/sys/class/hidraw')) {
        const devDir = `/sys/class/hidraw/${entry}/device`;
        const desc = readBytesFile(`${devDir}/report_descriptor`);
        const usbDir = findUsbAncestor(devDir);

        const vid = usbDir ? readTextFile(`${usbDir}/idVendor`).toLowerCase() : '';
        const pid = usbDir ? readTextFile(`${usbDir}/idProduct`).toLowerCase() : '';
        const manufacturer = usbDir ? readTextFile(`${usbDir}/manufacturer`) : '';
        const product = usbDir ? readTextFile(`${usbDir}/product`) : '';
        const serial = usbDir ? readTextFile(`${usbDir}/serial`) : '';

        const isFido = hasFidoUsagePage(desc);
        const isFlipper = isFlipperIdentity(vid, manufacturer, product, serial) ||
            (vid === FLIPPER_VID && pid === FLIPPER_U2F_PID);

        if (!isFido && !(vid === FLIPPER_VID && pid === FLIPPER_U2F_PID))
            continue;

        const mode = isFlipper ? DeviceMode.U2F_READY : DeviceMode.OTHER_FIDO_READY;
        fidoDevices.push({
            mode,
            vendorId: vid,
            productId: pid,
            manufacturer,
            product,
            serial,
            hidrawPath: `/dev/${entry}`,
            displayName: buildDisplayName(mode, product, serial),
        });
    }

    const flipperU2f = fidoDevices.find(d => d.mode === DeviceMode.U2F_READY);
    if (flipperU2f)
        return flipperU2f;

    // 2. Check USB devices for Flipper Zero in Normal USB / U2F / DFU mode
    const usbDevices = [];
    for (const entry of listDirNames('/sys/bus/usb/devices')) {
        const base = `/sys/bus/usb/devices/${entry}`;
        if (!GLib.file_test(`${base}/idVendor`, GLib.FileTest.IS_REGULAR) ||
            !GLib.file_test(`${base}/idProduct`, GLib.FileTest.IS_REGULAR))
            continue;

        const vid = readTextFile(`${base}/idVendor`).toLowerCase();
        const pid = readTextFile(`${base}/idProduct`).toLowerCase();
        const manufacturer = readTextFile(`${base}/manufacturer`);
        const product = readTextFile(`${base}/product`);
        const serial = readTextFile(`${base}/serial`);

        const isFlipper = isFlipperIdentity(vid, manufacturer, product, serial) ||
            (vid === FLIPPER_VID && pid === FLIPPER_U2F_PID);
        if (!isFlipper)
            continue;

        let mode = DeviceMode.NORMAL_USB;
        if (pid === FLIPPER_U2F_PID)
            mode = DeviceMode.U2F_READY;
        else if (pid === FLIPPER_DFU_PID)
            mode = DeviceMode.DFU;

        usbDevices.push({
            mode,
            vendorId: vid,
            productId: pid,
            manufacturer,
            product,
            serial,
            hidrawPath: '',
            displayName: buildDisplayName(mode, product, serial),
        });
    }

    const usbReady = usbDevices.find(d => d.mode === DeviceMode.U2F_READY);
    if (usbReady)
        return usbReady;
    const usbNormal = usbDevices.find(d => d.mode === DeviceMode.NORMAL_USB || d.mode === DeviceMode.DFU);
    if (usbNormal)
        return usbNormal;
    if (fidoDevices.length > 0)
        return fidoDevices[0];

    return {
        mode: DeviceMode.DISCONNECTED,
        vendorId: '',
        productId: '',
        manufacturer: '',
        product: '',
        serial: '',
        hidrawPath: '',
        displayName: 'Flipper Zero',
    };
}

function inspectPamText(content) {
    let inBlock = false;
    const blockLines = [];
    for (const rawLine of content.split('\n')) {
        const line = rawLine.trim();
        if (line.startsWith('# BEGIN flipper-login')) {
            inBlock = true;
            continue;
        }
        if (inBlock) {
            if (line.startsWith('# END flipper-login'))
                break;
            if (line.includes('pam_u2f.so'))
                blockLines.push(line);
        }
    }
    if (blockLines.length === 0)
        return {enabled: false, mode: null};

    const joined = blockLines.join('\n');
    if (joined.includes('default=die'))
        return {enabled: true, mode: 'standalone'};
    for (const ln of blockLines) {
        const parts = ln.split(/\s+/);
        if (parts.length >= 2 && parts[0] === 'auth') {
            if (parts[1] === 'required')
                return {enabled: true, mode: 'required'};
            if (parts[1] === 'sufficient')
                return {enabled: true, mode: 'sufficient'};
        }
    }
    return {enabled: true, mode: 'sufficient'};
}

export function readSystemLoginState() {
    const username = GLib.get_user_name();
    let keyCount = 0;
    let primaryDeviceName = 'Flipper Zero';

    const keysText = readTextFile('/etc/flipper-login/u2f_keys');
    if (keysText) {
        for (const rawLine of keysText.split('\n')) {
            const line = rawLine.trim();
            if (!line || line.startsWith('#'))
                continue;
            const parts = line.split(':');
            if (parts[0].trim() === username) {
                keyCount = parts.slice(1).filter(t => t.trim().length > 0).length;
                break;
            }
        }
    }

    const metaText = readTextFile('/etc/flipper-login/metadata.json');
    if (metaText) {
        try {
            const meta = JSON.parse(metaText);
            const keysObj = meta && meta.keys ? meta.keys : {};
            for (const entry of Object.values(keysObj)) {
                if (entry && entry.username === username && entry.label) {
                    primaryDeviceName = String(entry.label);
                    break;
                }
            }
        } catch {
            // Ignore malformed metadata
        }
    }

    const enabledServices = [];
    let activeMode = null;
    for (const svc of PAM_SERVICES) {
        const path = GLib.file_test(svc.etc, GLib.FileTest.IS_REGULAR)
            ? svc.etc
            : (GLib.file_test(svc.vendor, GLib.FileTest.IS_REGULAR) ? svc.vendor : null);
        if (!path)
            continue;
        const {enabled, mode} = inspectPamText(readTextFile(path));
        if (enabled) {
            enabledServices.push(svc.label);
            if (!activeMode)
                activeMode = mode;
        }
    }

    const udevUnplugLock = GLib.file_test(
        '/etc/udev/rules.d/71-flipper-lock-on-unplug.rules',
        GLib.FileTest.IS_REGULAR,
    );

    return {
        username,
        keyCount,
        primaryDeviceName,
        enabledServices,
        activeMode,
        udevUnplugLock,
    };
}
