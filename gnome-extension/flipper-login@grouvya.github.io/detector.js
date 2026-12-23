// Pure sysfs + PAM read-only detector, helper locator, and shared settings JSON sync
// for the Flipper Login GNOME Shell extension (zero blocking subprocesses).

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

export const PAM_SERVICE_SPECS = [
    {id: 'gdm-password', label: 'Desktop Login & Lock Screen (GDM)', shortLabel: 'GDM', etc: '/etc/pam.d/gdm-password', vendor: '/usr/lib/pam.d/gdm-password'},
    {id: 'sudo', label: 'Terminal sudo Commands', shortLabel: 'sudo', etc: '/etc/pam.d/sudo', vendor: '/usr/lib/pam.d/sudo'},
    {id: 'polkit-1', label: 'GUI Admin Prompts (Polkit)', shortLabel: 'Polkit', etc: '/etc/pam.d/polkit-1', vendor: '/usr/lib/pam.d/polkit-1'},
    {id: 'login', label: 'Console / TTY Login', shortLabel: 'TTY', etc: '/etc/pam.d/login', vendor: '/usr/lib/pam.d/login'},
];

const POLKIT_UNIT_PATH = '/usr/lib/systemd/system/polkit-agent-helper@.service';
const POLKIT_DROPIN_PATH = '/etc/systemd/system/polkit-agent-helper@.service.d/flipper-login.conf';
const UNPLUG_RULE_PATH = '/etc/udev/rules.d/71-flipper-lock-on-unplug.rules';
const TEXT_DECODER = new TextDecoder('utf-8');
const TEXT_ENCODER = new TextEncoder();

export function getSharedSettingsPath() {
    return `${GLib.get_home_dir()}/.config/flipper-login/settings.json`;
}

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

function resolveSysfsRealpath(linkPath) {
    try {
        const target = GLib.file_read_link(linkPath);
        if (!target)
            return linkPath;
        const parent = GLib.path_get_dirname(linkPath);
        return GLib.canonicalize_filename(target, parent);
    } catch {
        return linkPath;
    }
}

function findUsbAncestorForHidraw(entryName) {
    // /sys/class/hidraw/hidrawN is itself a symlink to ../../devices/.../hidraw/hidrawN
    const realHidraw = resolveSysfsRealpath(`/sys/class/hidraw/${entryName}`);
    let current = GLib.path_get_dirname(realHidraw);
    for (let i = 0; i < 10 && current && current !== '/'; i++) {
        if (GLib.file_test(`${current}/idVendor`, GLib.FileTest.IS_REGULAR) &&
            GLib.file_test(`${current}/idProduct`, GLib.FileTest.IS_REGULAR))
            return current;
        current = GLib.path_get_dirname(current);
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
    const fidoDevices = [];
    for (const entry of listDirNames('/sys/class/hidraw')) {
        const devDir = `/sys/class/hidraw/${entry}/device`;
        const desc = readBytesFile(`${devDir}/report_descriptor`);
        const usbDir = findUsbAncestorForHidraw(entry);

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

function computeKeyId(rawToken) {
    const checksum = new GLib.Checksum(GLib.ChecksumType.SHA256);
    checksum.update(TEXT_ENCODER.encode(rawToken.trim()));
    return checksum.get_string().slice(0, 12);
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

function hasPamU2fModule() {
    const paths = [
        '/usr/lib/x86_64-linux-gnu/security/pam_u2f.so',
        '/usr/lib/aarch64-linux-gnu/security/pam_u2f.so',
        '/lib/x86_64-linux-gnu/security/pam_u2f.so',
        '/usr/lib/security/pam_u2f.so',
        '/lib/security/pam_u2f.so',
    ];
    return paths.some(p => GLib.file_test(p, GLib.FileTest.IS_REGULAR));
}

function checkPolkitNeedsFix(polkitEnabled) {
    if (!polkitEnabled || !GLib.file_test(POLKIT_UNIT_PATH, GLib.FileTest.IS_REGULAR))
        return false;
    if (!GLib.file_test(POLKIT_DROPIN_PATH, GLib.FileTest.IS_REGULAR))
        return true;
    const text = readTextFile(POLKIT_DROPIN_PATH);
    return !(
        text.includes('PrivateDevices=no') &&
        text.includes('PrivateNetwork=no') &&
        text.includes('DevicePolicy=auto') &&
        text.includes('DeviceAllow=/dev/urandom r') &&
        text.includes('DeviceAllow=char-hidraw rw')
    );
}

export function locateHelperScript() {
    const directCandidates = [
        '/usr/lib/flipper-login/flipper_login/helper.py',
        `${GLib.get_home_dir()}/.local/share/flipper-login/flipper_login/helper.py`,
    ];
    for (const path of directCandidates) {
        if (GLib.file_test(path, GLib.FileTest.IS_REGULAR))
            return path;
    }

    // Parse ~/.local/bin/flipper-login wrapper created by scripts/install.sh
    const wrapperPath = `${GLib.get_home_dir()}/.local/bin/flipper-login`;
    const wrapperText = readTextFile(wrapperPath);
    if (wrapperText) {
        const match = wrapperText.match(/["']([^"']+\/flipper_login\.py)["']/);
        if (match && match[1]) {
            const dir = GLib.path_get_dirname(match[1]);
            const helper = `${dir}/flipper_login/helper.py`;
            if (GLib.file_test(helper, GLib.FileTest.IS_REGULAR))
                return helper;
        }
    }

    return null;
}

export function readSystemLoginState() {
    const username = GLib.get_user_name();
    const keys = [];
    let metaKeys = {};

    const metaText = readTextFile('/etc/flipper-login/metadata.json');
    if (metaText) {
        try {
            const parsed = JSON.parse(metaText);
            if (parsed && typeof parsed.keys === 'object')
                metaKeys = parsed.keys;
        } catch {
            metaKeys = {};
        }
    }

    const keysText = readTextFile('/etc/flipper-login/u2f_keys');
    if (keysText) {
        for (const rawLine of keysText.split('\n')) {
            const line = rawLine.trim();
            if (!line || line.startsWith('#'))
                continue;
            const parts = line.split(':');
            if (parts[0].trim() !== username)
                continue;
            const tokens = parts.slice(1).map(t => t.trim()).filter(Boolean);
            tokens.forEach((tok, idx) => {
                const keyId = computeKeyId(tok);
                const info = metaKeys[keyId] || {};
                keys.push({
                    keyId,
                    username,
                    label: info.label || `Flipper Zero #${idx + 1}`,
                    addedAt: info.added_at || '',
                });
            });
            break;
        }
    }

    const primaryDeviceName = keys.length > 0 ? keys[0].label : 'Flipper Zero';

    const services = {};
    const enabledServices = [];
    let activeMode = null;
    for (const svc of PAM_SERVICE_SPECS) {
        const path = GLib.file_test(svc.etc, GLib.FileTest.IS_REGULAR)
            ? svc.etc
            : (GLib.file_test(svc.vendor, GLib.FileTest.IS_REGULAR) ? svc.vendor : null);
        if (!path) {
            services[svc.id] = {id: svc.id, label: svc.label, shortLabel: svc.shortLabel, available: false, enabled: false, mode: null};
            continue;
        }
        const {enabled, mode} = inspectPamText(readTextFile(path));
        services[svc.id] = {id: svc.id, label: svc.label, shortLabel: svc.shortLabel, available: true, enabled, mode};
        if (enabled) {
            enabledServices.push(svc.shortLabel);
            if (!activeMode)
                activeMode = mode;
        }
    }

    const hasPamu2fcfg = Boolean(GLib.find_program_in_path('pamu2fcfg'));
    const hasPamModule = hasPamU2fModule();
    const udevUnplugLock = GLib.file_test(UNPLUG_RULE_PATH, GLib.FileTest.IS_REGULAR);
    const polkitEnabled = Boolean(services['polkit-1'] && services['polkit-1'].enabled);

    return {
        username,
        keys,
        keyCount: keys.length,
        primaryDeviceName,
        services,
        enabledServices,
        activeMode: activeMode || 'standalone',
        hasAnyEnabled: enabledServices.length > 0,
        udevUnplugLock,
        hasPamu2fcfg,
        hasPamModule,
        prerequisitesReady: hasPamu2fcfg && hasPamModule,
        polkitNeedsFix: checkPolkitNeedsFix(polkitEnabled),
        helperPath: locateHelperScript(),
    };
}

export function loadSharedSettingsJson() {
    const text = readTextFile(getSharedSettingsPath());
    if (!text)
        return null;
    try {
        const data = JSON.parse(text);
        return data && typeof data === 'object' ? data : null;
    } catch {
        return null;
    }
}

export function saveSharedSettingsJson(settingsObj) {
    const path = getSharedSettingsPath();
    const dir = GLib.path_get_dirname(path);
    GLib.mkdir_with_parents(dir, 0o755);

    const payload = `${JSON.stringify(settingsObj, Object.keys(settingsObj).sort(), 2)}\n`;
    const existing = readTextFile(path);
    if (existing && `${existing}\n` === payload)
        return;

    const tmpPath = `${path}.tmp.${GLib.get_monotonic_time()}`;
    try {
        GLib.file_set_contents(tmpPath, TEXT_ENCODER.encode(payload));
        const tmpFile = Gio.File.new_for_path(tmpPath);
        const destFile = Gio.File.new_for_path(path);
        tmpFile.move(destFile, Gio.FileCopyFlags.OVERWRITE, null, null);
    } catch {
        try {
            GLib.unlink(tmpPath);
        } catch {
            // Ignore cleanup failure
        }
    }
}
