// Flipper Login GNOME Shell Extension (GNOME 46–50)
// Top-bar indicator, live Flipper Zero U2F status, PAM readout, and debounced Lock on Unplug.

import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GioUnix from 'gi://GioUnix';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

import {DeviceMode, detectFlipper, readSystemLoginState} from './detector.js';

const UNPLUG_DEBOUNCE_SECONDS = 3;

const FlipperIndicator = GObject.registerClass(
class FlipperIndicator extends PanelMenu.Button {
    _init(extension) {
        super._init(0.0, 'Flipper Login', false);
        this._extension = extension;
        this._settings = extension.getSettings();
        this._lastMode = null;
        this._wasEverConnected = false;
        this._pollSourceId = 0;
        this._unplugLockSourceId = 0;
        this._settingsChangedIds = [];

        // Top-bar icon + optional status label
        this._panelBox = new St.BoxLayout({
            style_class: 'panel-status-menu-box flipper-panel-box',
        });

        const iconFile = Gio.File.new_for_path(
            `${extension.path}/icons/flipper-login-symbolic.svg`,
        );
        this._icon = new St.Icon({
            gicon: new Gio.FileIcon({file: iconFile}),
            style_class: 'system-status-icon flipper-panel-icon',
        });

        this._dot = new St.Widget({
            style_class: 'flipper-status-dot flipper-dot-offline',
            y_align: Clutter.ActorAlign.CENTER,
        });

        this._panelLabel = new St.Label({
            text: '',
            y_align: Clutter.ActorAlign.CENTER,
            style_class: 'flipper-panel-label',
        });

        this._panelBox.add_child(this._icon);
        this._panelBox.add_child(this._dot);
        this._panelBox.add_child(this._panelLabel);
        this.add_child(this._panelBox);

        this._buildMenu();
        this._connectSettings();

        // Refresh immediately whenever the user opens the menu
        this._menuOpenId = this.menu.connect('open-state-changed', (_menu, isOpen) => {
            if (isOpen)
                this._refresh(false);
        });

        this._refresh(false);
        this._restartPolling();
    }

    _buildMenu() {
        // 1. Device status header block
        const headerItem = new PopupMenu.PopupBaseMenuItem({
            reactive: false,
            can_focus: false,
            style_class: 'flipper-header-item',
        });
        const headerBox = new St.BoxLayout({
            vertical: true,
            x_expand: true,
            style_class: 'flipper-header-box',
        });
        const titleRow = new St.BoxLayout({
            x_expand: true,
            style_class: 'flipper-title-row',
        });

        this._deviceTitle = new St.Label({
            text: 'Flipper Zero',
            x_expand: true,
            style_class: 'flipper-device-title',
        });
        this._statusBadge = new St.Label({
            text: 'Scanning',
            y_align: Clutter.ActorAlign.CENTER,
            style_class: 'flipper-badge flipper-badge-offline',
        });
        titleRow.add_child(this._deviceTitle);
        titleRow.add_child(this._statusBadge);

        this._deviceSubtitle = new St.Label({
            text: 'Connect Flipper Zero and open Apps → USB → U2F',
            style_class: 'flipper-device-subtitle',
        });
        this._deviceSubtitle.clutter_text.line_wrap = true;

        headerBox.add_child(titleRow);
        headerBox.add_child(this._deviceSubtitle);
        headerItem.add_child(headerBox);
        this.menu.addMenuItem(headerItem);

        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        // 2. Ubuntu PAM login status readout
        this._modeInfoItem = new PopupMenu.PopupMenuItem('Login Mode: Checking…', {
            reactive: false,
            can_focus: false,
        });
        this._modeInfoItem.label.add_style_class_name('flipper-meta-label');
        this.menu.addMenuItem(this._modeInfoItem);

        this._servicesInfoItem = new PopupMenu.PopupMenuItem('Protected: Checking…', {
            reactive: false,
            can_focus: false,
        });
        this._servicesInfoItem.label.add_style_class_name('flipper-meta-label');
        this.menu.addMenuItem(this._servicesInfoItem);

        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        // 3. Session Lock-on-Unplug quick switch
        this._unplugLockSwitch = new PopupMenu.PopupSwitchMenuItem(
            'Lock Screen on Unplug',
            this._settings.get_boolean('session-unplug-lock'),
        );
        this._unplugLockSwitch.connect('toggled', (_item, state) => {
            this._settings.set_boolean('session-unplug-lock', state);
        });
        this.menu.addMenuItem(this._unplugLockSwitch);

        // 4. Quick actions
        const lockNowItem = new PopupMenu.PopupImageMenuItem(
            'Lock Screen Now',
            'system-lock-screen-symbolic',
        );
        lockNowItem.connect('activate', () => {
            this.menu.close();
            Main.screenShield.lock(true);
        });
        this.menu.addMenuItem(lockNowItem);

        const openAppItem = new PopupMenu.PopupImageMenuItem(
            'Open Flipper Login App',
            'preferences-system-symbolic',
        );
        openAppItem.connect('activate', () => {
            this.menu.close();
            this._launchApp();
        });
        this.menu.addMenuItem(openAppItem);

        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        const prefsItem = new PopupMenu.PopupImageMenuItem(
            'Extension Settings',
            'emblem-system-symbolic',
        );
        prefsItem.connect('activate', () => {
            this.menu.close();
            this._extension.openPreferences();
        });
        this.menu.addMenuItem(prefsItem);
    }

    _connectSettings() {
        const keys = [
            'show-status-label',
            'hide-when-disconnected',
            'session-unplug-lock',
            'poll-interval',
        ];
        for (const key of keys) {
            const id = this._settings.connect(`changed::${key}`, () => {
                if (key === 'poll-interval') {
                    this._restartPolling();
                } else if (key === 'session-unplug-lock') {
                    const enabled = this._settings.get_boolean('session-unplug-lock');
                    this._unplugLockSwitch.setToggleState(enabled);
                    if (!enabled)
                        this._cancelPendingUnplugLock();
                }
                this._refresh(false);
            });
            this._settingsChangedIds.push(id);
        }
    }

    _restartPolling() {
        if (this._pollSourceId) {
            GLib.Source.remove(this._pollSourceId);
            this._pollSourceId = 0;
        }
        const seconds = Math.max(1, Math.min(10, this._settings.get_int('poll-interval')));
        this._pollSourceId = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, seconds, () => {
            this._refresh(true);
            return GLib.SOURCE_CONTINUE;
        });
    }

    _cancelPendingUnplugLock() {
        if (this._unplugLockSourceId) {
            GLib.Source.remove(this._unplugLockSourceId);
            this._unplugLockSourceId = 0;
        }
    }

    _scheduleUnplugLock(deviceName) {
        this._cancelPendingUnplugLock();
        if (!this._settings.get_boolean('session-unplug-lock'))
            return;

        this._unplugLockSourceId = GLib.timeout_add_seconds(
            GLib.PRIORITY_DEFAULT,
            UNPLUG_DEBOUNCE_SECONDS,
            () => {
                this._unplugLockSourceId = 0;
                const current = detectFlipper();
                if (current.mode === DeviceMode.DISCONNECTED) {
                    if (this._settings.get_boolean('notify-on-change'))
                        Main.notify('Flipper Login', `${deviceName} unplugged — locking screen.`);
                    Main.screenShield.lock(true);
                }
                return GLib.SOURCE_REMOVE;
            },
        );
    }

    _refresh(allowTransitionEffects) {
        const flipper = detectFlipper();
        const sys = readSystemLoginState();
        const prevMode = this._lastMode;
        const modeChanged = prevMode !== null && prevMode !== flipper.mode;

        const isConnected = flipper.mode !== DeviceMode.DISCONNECTED;
        if (isConnected) {
            this._wasEverConnected = true;
            this._cancelPendingUnplugLock();
        }

        // Update visibility preference
        const hideOffline = this._settings.get_boolean('hide-when-disconnected');
        this.visible = !(hideOffline && !isConnected);

        // Update top-bar status dot & optional label
        this._dot.remove_style_class_name('flipper-dot-ready');
        this._dot.remove_style_class_name('flipper-dot-normal');
        this._dot.remove_style_class_name('flipper-dot-offline');

        this._statusBadge.remove_style_class_name('flipper-badge-ready');
        this._statusBadge.remove_style_class_name('flipper-badge-normal');
        this._statusBadge.remove_style_class_name('flipper-badge-offline');

        let shortLabel = '';
        const friendlyName = (flipper.displayName && flipper.displayName !== 'U2F Token')
            ? flipper.displayName
            : (sys.primaryDeviceName || 'Flipper Zero');

        if (flipper.mode === DeviceMode.U2F_READY || flipper.mode === DeviceMode.OTHER_FIDO_READY) {
            this._dot.add_style_class_name('flipper-dot-ready');
            this._statusBadge.add_style_class_name('flipper-badge-ready');
            this._statusBadge.text = 'U2F Ready';
            this._deviceTitle.text = friendlyName;
            this._deviceSubtitle.text = flipper.hidrawPath
                ? `Ready to unlock Ubuntu · ${flipper.hidrawPath}`
                : 'Ready to unlock Ubuntu (FIDO U2F)';
            shortLabel = 'U2F Ready';
        } else if (flipper.mode === DeviceMode.NORMAL_USB) {
            this._dot.add_style_class_name('flipper-dot-normal');
            this._statusBadge.add_style_class_name('flipper-badge-normal');
            this._statusBadge.text = 'Open U2F';
            this._deviceTitle.text = friendlyName;
            this._deviceSubtitle.text = 'On Flipper Zero: Apps → USB → U2F';
            shortLabel = 'Open U2F';
        } else if (flipper.mode === DeviceMode.DFU) {
            this._dot.add_style_class_name('flipper-dot-normal');
            this._statusBadge.add_style_class_name('flipper-badge-normal');
            this._statusBadge.text = 'DFU Mode';
            this._deviceTitle.text = 'Flipper Zero (DFU)';
            this._deviceSubtitle.text = 'Reboot Flipper Zero and open Apps → USB → U2F';
            shortLabel = 'DFU';
        } else {
            this._dot.add_style_class_name('flipper-dot-offline');
            this._statusBadge.add_style_class_name('flipper-badge-offline');
            this._statusBadge.text = 'Disconnected';
            this._deviceTitle.text = sys.primaryDeviceName || 'Flipper Zero';
            this._deviceSubtitle.text = 'Plug in via USB-C and open Apps → USB → U2F';
            shortLabel = 'Offline';
        }

        const showLabel = this._settings.get_boolean('show-status-label');
        this._panelLabel.visible = showLabel;
        this._panelLabel.text = showLabel ? shortLabel : '';

        // Update PAM readout
        const modeMap = {
            standalone: 'Flipper Only (Standalone)',
            sufficient: 'Password Fallback',
            required: 'Two-Factor (2FA)',
        };
        const modeText = sys.activeMode ? (modeMap[sys.activeMode] || sys.activeMode) : 'Not Enabled';
        const keysText = sys.keyCount === 1 ? '1 key' : `${sys.keyCount} keys`;
        this._modeInfoItem.label.text = `Mode: ${modeText} (${keysText})`;

        const svcText = sys.enabledServices.length > 0
            ? sys.enabledServices.join(', ')
            : 'None enabled';
        const lockTag = (sys.udevUnplugLock || this._settings.get_boolean('session-unplug-lock'))
            ? ' · Unplug Lock ON'
            : '';
        this._servicesInfoItem.label.text = `Active: ${svcText}${lockTag}`;

        // Handle connect/disconnect transitions
        if (allowTransitionEffects && modeChanged) {
            const notify = this._settings.get_boolean('notify-on-change');
            if (flipper.mode === DeviceMode.U2F_READY && notify) {
                Main.notify(
                    'Flipper Login',
                    `${flipper.displayName} is in U2F mode and ready to unlock Ubuntu.`,
                );
            } else if (
                flipper.mode === DeviceMode.DISCONNECTED &&
                this._wasEverConnected
            ) {
                if (this._settings.get_boolean('session-unplug-lock')) {
                    this._scheduleUnplugLock(sys.primaryDeviceName || 'Flipper Zero');
                } else if (notify) {
                    Main.notify(
                        'Flipper Login',
                        `${sys.primaryDeviceName || 'Flipper Zero'} disconnected.`,
                    );
                }
            }
        }

        this._lastMode = flipper.mode;
    }

    _launchApp() {
        const desktopIds = [
            'io.github.grouvya.FlipperLogin.desktop',
            'flipper-login.desktop',
            'flipper-login_flipper-login.desktop',
        ];
        for (const desktopId of desktopIds) {
            const DesktopAppInfo = GioUnix?.DesktopAppInfo ?? Gio.DesktopAppInfo;
            const appInfo = DesktopAppInfo.new(desktopId);
            if (appInfo) {
                try {
                    appInfo.launch([], null);
                    return;
                } catch {
                    // Fall through to binary launcher
                }
            }
        }

        const home = GLib.get_home_dir();
        const candidates = [
            `${home}/.local/bin/flipper-login`,
            '/usr/bin/flipper-login',
            '/snap/bin/flipper-login',
        ];
        for (const bin of candidates) {
            if (GLib.file_test(bin, GLib.FileTest.IS_EXECUTABLE)) {
                try {
                    Gio.Subprocess.new([bin], Gio.SubprocessFlags.NONE);
                    return;
                } catch {
                    // Try next candidate
                }
            }
        }

        Main.notify('Flipper Login', 'Could not find the Flipper Login app installed on this system.');
    }

    destroy() {
        this._cancelPendingUnplugLock();
        if (this._pollSourceId) {
            GLib.Source.remove(this._pollSourceId);
            this._pollSourceId = 0;
        }
        if (this._menuOpenId) {
            this.menu.disconnect(this._menuOpenId);
            this._menuOpenId = 0;
        }
        for (const id of this._settingsChangedIds)
            this._settings.disconnect(id);
        this._settingsChangedIds = [];
        this._settings = null;
        this._extension = null;
        super.destroy();
    }
});

export default class FlipperLoginExtension extends Extension {
    enable() {
        this._indicator = new FlipperIndicator(this);
        Main.panel.addToStatusArea(this.uuid, this._indicator, 1, 'right');
    }

    disable() {
        if (this._indicator) {
            this._indicator.destroy();
            this._indicator = null;
        }
    }
}
