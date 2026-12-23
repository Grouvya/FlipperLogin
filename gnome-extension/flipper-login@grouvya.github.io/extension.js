// Flipper Login GNOME Shell Extension (GNOME 46–50)
// Full feature parity with the Flipper Login desktop app + real-time bidirectional settings sync.

import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

import {
    DeviceMode,
    PAM_SERVICE_SPECS,
    detectFlipper,
    getSharedSettingsPath,
    loadSharedSettingsJson,
    readSystemLoginState,
    saveSharedSettingsJson,
} from './detector.js';

const UNPLUG_DEBOUNCE_SECONDS = 4;

const AUTH_MODES = [
    {id: 'standalone', label: 'Flipper Only (Standalone — No Password)'},
    {id: 'sufficient', label: 'Password Fallback (Flipper OR Password)'},
    {id: 'required', label: 'Two-Factor (Password AND Flipper)'},
];

const THEME_OPTIONS = [
    {id: 'system', label: 'System Theme'},
    {id: 'light', label: 'Light Theme'},
    {id: 'dark', label: 'Dark Theme'},
];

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
        this._fileMonitor = null;
        this._fileMonitorId = 0;
        this._sysMonitors = [];
        this._syncingSettings = false;
        this._busy = false;
        this._updatingMenu = false;
        this._pendingRestoreConfirm = false;
        this._pendingRemoveKeyId = null;
        this._lastKeysSignature = null;

        this._sys = null;
        this._flipper = null;
        this._modeItems = {};
        this._serviceSwitches = {};
        this._themeItems = {};

        // Top-bar icon + status dot + optional label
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

        this._syncToSharedJson();
        this._buildMenu();
        this._connectSettings();
        this._watchSharedSettings();
        this._watchSystemFiles();

        this._menuOpenId = this.menu.connect('open-state-changed', (_menu, isOpen) => {
            if (isOpen) {
                this._pendingRestoreConfirm = false;
                this._pendingRemoveKeyId = null;
                this._refresh(false);
            }
        });

        this._refresh(false);
        this._restartPolling();
    }

    // ── Bidirectional Settings Sync (GSettings <-> ~/.config/flipper-login/settings.json) ──

    _settingsToJsonObj() {
        return {
            theme: this._settings.get_string('theme'),
            show_status_label: this._settings.get_boolean('show-status-label'),
            hide_when_disconnected: this._settings.get_boolean('hide-when-disconnected'),
            notify_on_change: this._settings.get_boolean('notify-on-change'),
            session_unplug_lock: this._settings.get_boolean('session-unplug-lock'),
            poll_interval: this._settings.get_int('poll-interval'),
        };
    }

    _syncToSharedJson() {
        if (this._syncingSettings || !this._settings)
            return;
        saveSharedSettingsJson(this._settingsToJsonObj());
    }

    _syncFromSharedJson() {
        if (this._syncingSettings || !this._settings)
            return;
        const data = loadSharedSettingsJson();
        if (!data) {
            this._syncToSharedJson();
            return;
        }
        this._syncingSettings = true;
        try {
            if (typeof data.theme === 'string' &&
                ['system', 'light', 'dark'].includes(data.theme) &&
                this._settings.get_string('theme') !== data.theme)
                this._settings.set_string('theme', data.theme);

            if (typeof data.show_status_label === 'boolean' &&
                this._settings.get_boolean('show-status-label') !== data.show_status_label)
                this._settings.set_boolean('show-status-label', data.show_status_label);

            if (typeof data.hide_when_disconnected === 'boolean' &&
                this._settings.get_boolean('hide-when-disconnected') !== data.hide_when_disconnected)
                this._settings.set_boolean('hide-when-disconnected', data.hide_when_disconnected);

            if (typeof data.notify_on_change === 'boolean' &&
                this._settings.get_boolean('notify-on-change') !== data.notify_on_change)
                this._settings.set_boolean('notify-on-change', data.notify_on_change);

            if (typeof data.session_unplug_lock === 'boolean' &&
                this._settings.get_boolean('session-unplug-lock') !== data.session_unplug_lock)
                this._settings.set_boolean('session-unplug-lock', data.session_unplug_lock);

            if (typeof data.poll_interval === 'number') {
                const clamped = Math.max(1, Math.min(10, Math.round(data.poll_interval)));
                if (this._settings.get_int('poll-interval') !== clamped)
                    this._settings.set_int('poll-interval', clamped);
            }
        } finally {
            this._syncingSettings = false;
        }
    }

    _watchSharedSettings() {
        try {
            const path = getSharedSettingsPath();
            GLib.mkdir_with_parents(GLib.path_get_dirname(path), 0o755);
            const file = Gio.File.new_for_path(path);
            this._fileMonitor = file.monitor_file(Gio.FileMonitorFlags.NONE, null);
            this._fileMonitorId = this._fileMonitor.connect(
                'changed',
                (_mon, _f, _other, eventType) => {
                    if (eventType === Gio.FileMonitorEvent.CHANGES_DONE_HINT ||
                        eventType === Gio.FileMonitorEvent.CREATED ||
                        eventType === Gio.FileMonitorEvent.MOVED_IN) {
                        this._syncFromSharedJson();
                        this._refresh(false);
                    }
                },
            );
        } catch {
            this._fileMonitor = null;
        }
    }

    _watchSystemFiles() {
        const dirs = ['/etc/flipper-login', '/etc/pam.d', '/etc/udev/rules.d'];
        for (const dirPath of dirs) {
            if (!GLib.file_test(dirPath, GLib.FileTest.IS_DIR))
                continue;
            try {
                const mon = Gio.File.new_for_path(dirPath).monitor_directory(
                    Gio.FileMonitorFlags.NONE,
                    null,
                );
                const id = mon.connect('changed', (_m, _f, _other, eventType) => {
                    if (eventType === Gio.FileMonitorEvent.CHANGES_DONE_HINT ||
                        eventType === Gio.FileMonitorEvent.CREATED ||
                        eventType === Gio.FileMonitorEvent.DELETED ||
                        eventType === Gio.FileMonitorEvent.MOVED_IN)
                        this._refresh(false);
                });
                this._sysMonitors.push({mon, id});
            } catch {
                // Ignore if directory cannot be monitored
            }
        }
    }

    // ── Menu Construction (Full App Parity) ──

    _buildMenu() {
        // 1. Live Device Status Header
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

        // Conditional alert actions (prerequisites / Polkit drop-in fix)
        this._installDepsItem = new PopupMenu.PopupImageMenuItem(
            'Install Ubuntu U2F Support (libpam-u2f)',
            'system-software-install-symbolic',
        );
        this._installDepsItem.connect('activate', () => {
            this.menu.close();
            this._runHelperAction(['install-deps'], 'Installing Ubuntu U2F packages…', () => {
                Main.notify('Flipper Login', 'Ubuntu U2F packages and udev rule installed!');
            });
        });
        this._installDepsItem.visible = false;
        this.menu.addMenuItem(this._installDepsItem);

        this._fixPolkitItem = new PopupMenu.PopupImageMenuItem(
            'Copy Polkit USB HID Fix Command',
            'dialog-warning-symbolic',
        );
        this._fixPolkitItem.connect('activate', () => {
            const helper = this._sys?.helperPath;
            if (helper) {
                const cmd = `sudo python3 ${helper} fix-polkit`;
                St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, cmd);
                Main.notify(
                    'Flipper Login',
                    'Polkit fix command copied! Run it once in Terminal with sudo.',
                );
            }
        });
        this._fixPolkitItem.visible = false;
        this.menu.addMenuItem(this._fixPolkitItem);

        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        // 2. Authentication Mode Submenu
        this._modeSubmenu = new PopupMenu.PopupSubMenuMenuItem('Mode: Checking…', true);
        this._modeSubmenu.icon.icon_name = 'security-high-symbolic';
        for (const m of AUTH_MODES) {
            const item = new PopupMenu.PopupMenuItem(m.label);
            item.connect('activate', () => {
                this._applyPamMutation({mode: m.id});
            });
            this._modeItems[m.id] = item;
            this._modeSubmenu.menu.addMenuItem(item);
        }
        this.menu.addMenuItem(this._modeSubmenu);

        // 3. Ubuntu Login Services Submenu (GDM, sudo, Polkit, TTY)
        this._servicesSubmenu = new PopupMenu.PopupSubMenuMenuItem('Ubuntu Login Services', true);
        this._servicesSubmenu.icon.icon_name = 'changes-prevent-symbolic';
        for (const spec of PAM_SERVICE_SPECS) {
            const sw = new PopupMenu.PopupSwitchMenuItem(spec.label, false);
            sw.connect('toggled', (_item, state) => {
                if (this._updatingMenu)
                    return;
                this._applyPamMutation({toggleService: {id: spec.id, enabled: state}});
            });
            this._serviceSwitches[spec.id] = sw;
            this._servicesSubmenu.menu.addMenuItem(sw);
        }
        this.menu.addMenuItem(this._servicesSubmenu);

        // 4. Registered Flipper Keys Submenu (Register, Test Login, List & Remove Keys)
        this._keysSubmenu = new PopupMenu.PopupSubMenuMenuItem('Registered Flipper Keys', true);
        this._keysSubmenu.icon.icon_name = 'dialog-password-symbolic';
        this.menu.addMenuItem(this._keysSubmenu);

        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        // 5. Unplug Lock switches + Lock Screen Now
        this._udevUnplugSwitch = new PopupMenu.PopupSwitchMenuItem(
            'Lock on Unplug (System udev)',
            false,
        );
        this._udevUnplugSwitch.connect('toggled', (_item, state) => {
            if (this._updatingMenu)
                return;
            this._applyPamMutation({lockOnUnplug: state});
        });
        this.menu.addMenuItem(this._udevUnplugSwitch);

        this._sessionUnplugSwitch = new PopupMenu.PopupSwitchMenuItem(
            'Lock on Unplug (GNOME Session)',
            this._settings.get_boolean('session-unplug-lock'),
        );
        this._sessionUnplugSwitch.connect('toggled', (_item, state) => {
            if (this._updatingMenu)
                return;
            this._settings.set_boolean('session-unplug-lock', state);
        });
        this.menu.addMenuItem(this._sessionUnplugSwitch);

        const lockNowItem = new PopupMenu.PopupImageMenuItem(
            'Lock Screen Now',
            'system-lock-screen-symbolic',
        );
        lockNowItem.connect('activate', () => {
            this.menu.close();
            Main.screenShield.lock(true);
        });
        this.menu.addMenuItem(lockNowItem);

        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        // 6. Safety, Recovery & App Theme Submenu
        this._toolsSubmenu = new PopupMenu.PopupSubMenuMenuItem('Safety, Theme & Recovery', true);
        this._toolsSubmenu.icon.icon_name = 'applications-utilities-symbolic';

        for (const opt of THEME_OPTIONS) {
            const tItem = new PopupMenu.PopupMenuItem(opt.label);
            tItem.connect('activate', () => {
                this._settings.set_string('theme', opt.id);
            });
            this._themeItems[opt.id] = tItem;
            this._toolsSubmenu.menu.addMenuItem(tItem);
        }

        this._toolsSubmenu.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        const copyRecItem = new PopupMenu.PopupImageMenuItem(
            'Copy Emergency Recovery Command',
            'edit-copy-symbolic',
        );
        copyRecItem.connect('activate', () => {
            const helper = this._sys?.helperPath || '/usr/lib/flipper-login/flipper_login/helper.py';
            St.Clipboard.get_default().set_text(
                St.ClipboardType.CLIPBOARD,
                `sudo python3 ${helper} restore-all`,
            );
            Main.notify('Flipper Login', 'Emergency recovery command copied to clipboard.');
        });
        this._toolsSubmenu.menu.addMenuItem(copyRecItem);

        this._restoreAllItem = new PopupMenu.PopupImageMenuItem(
            'Restore Default Ubuntu Login',
            'edit-undo-symbolic',
        );
        this._restoreAllItem.connect('activate', () => {
            if (!this._pendingRestoreConfirm) {
                this._pendingRestoreConfirm = true;
                this._restoreAllItem.label.text = 'Confirm: Restore Default Ubuntu Login';
                Main.notify(
                    'Flipper Login',
                    'Click "Confirm: Restore Default Ubuntu Login" again to remove Flipper PAM rules.',
                );
                return;
            }
            this._pendingRestoreConfirm = false;
            this._restoreAllItem.label.text = 'Restore Default Ubuntu Login';
            this.menu.close();
            this._runHelperAction(['restore-all'], 'Restoring default Ubuntu login…', () => {
                Main.notify('Flipper Login', 'Default Ubuntu password login restored.');
            });
        });
        this._toolsSubmenu.menu.addMenuItem(this._restoreAllItem);

        this.menu.addMenuItem(this._toolsSubmenu);

        // 7. Open App & Extension Preferences
        const openAppItem = new PopupMenu.PopupImageMenuItem(
            'Open Flipper Login App',
            'preferences-system-symbolic',
        );
        openAppItem.connect('activate', () => {
            this.menu.close();
            this._launchApp();
        });
        this.menu.addMenuItem(openAppItem);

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

    _rebuildKeysSubmenu(sys, flipper) {
        this._keysSubmenu.menu.removeAll();

        const regItem = new PopupMenu.PopupImageMenuItem(
            'Register Connected Flipper Zero',
            'list-add-symbolic',
        );
        regItem.setSensitive(sys.prerequisitesReady && !this._busy);
        regItem.connect('activate', () => {
            if (flipper.mode !== DeviceMode.U2F_READY && flipper.mode !== DeviceMode.OTHER_FIDO_READY) {
                Main.notify(
                    'Flipper Login',
                    'Open Apps → USB → U2F on your Flipper Zero first, then try Register again.',
                );
                return;
            }
            this.menu.close();
            const label = (flipper.displayName && flipper.displayName !== 'U2F Token')
                ? flipper.displayName
                : (sys.primaryDeviceName || 'Flipper Zero');
            this._runHelperAction(
                ['register-key', '--user', sys.username, '--label', label],
                'Press OK on your Flipper Zero to confirm registration…',
                res => {
                    const name = res?.key?.label || label;
                    Main.notify('Flipper Login', `Registered '${name}' successfully!`);
                },
            );
        });
        this._keysSubmenu.menu.addMenuItem(regItem);

        const testItem = new PopupMenu.PopupImageMenuItem(
            'Test Flipper Login (Live PAM)',
            'security-high-symbolic',
        );
        testItem.setSensitive(sys.prerequisitesReady && sys.keyCount > 0 && !this._busy);
        testItem.connect('activate', () => {
            if (flipper.mode !== DeviceMode.U2F_READY && flipper.mode !== DeviceMode.OTHER_FIDO_READY) {
                Main.notify(
                    'Flipper Login',
                    'Open Apps → USB → U2F on your Flipper Zero first before testing.',
                );
                return;
            }
            this.menu.close();
            this._runHelperAction(
                ['test-auth', '--user', sys.username],
                'Press OK on your Flipper Zero to verify PAM login…',
                res => {
                    if (res && res.ok)
                        Main.notify('Flipper Login', 'Authentication Succeeded! (PAM_SUCCESS)');
                    else
                        Main.notify('Flipper Login', `Authentication Failed: ${res?.detail || 'Unknown error'}`);
                },
            );
        });
        this._keysSubmenu.menu.addMenuItem(testItem);

        this._keysSubmenu.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        if (sys.keys.length === 0) {
            const empty = new PopupMenu.PopupMenuItem('No keys registered yet', {
                reactive: false,
                can_focus: false,
            });
            this._keysSubmenu.menu.addMenuItem(empty);
            return;
        }

        for (const key of sys.keys) {
            const isArmed = this._pendingRemoveKeyId === key.keyId;
            const text = isArmed
                ? `Confirm Remove: ${key.label} (${key.keyId})`
                : `${key.label} · ${key.keyId}  [Remove]`;
            const item = new PopupMenu.PopupImageMenuItem(text, 'user-trash-symbolic');
            item.setSensitive(!this._busy);
            item.connect('activate', () => {
                if (this._pendingRemoveKeyId !== key.keyId) {
                    this._pendingRemoveKeyId = key.keyId;
                    this._rebuildKeysSubmenu(this._sys, this._flipper);
                    Main.notify(
                        'Flipper Login',
                        `Click "${key.label}" again to confirm removing this key.`,
                    );
                    return;
                }
                this._pendingRemoveKeyId = null;
                this.menu.close();
                this._runHelperAction(
                    ['remove-key', '--user', sys.username, '--key-id', key.keyId],
                    `Removing key '${key.label}'…`,
                    () => {
                        Main.notify('Flipper Login', `Removed key '${key.label}'.`);
                    },
                );
            });
            this._keysSubmenu.menu.addMenuItem(item);
        }
    }

    // ── Async Privileged Helper Execution via pkexec (Never Blocks GNOME Shell) ──

    _applyPamMutation({mode = null, toggleService = null, lockOnUnplug = null}) {
        const sys = this._sys || readSystemLoginState();
        if (!sys.prerequisitesReady || sys.keyCount === 0) {
            Main.notify(
                'Flipper Login',
                'Register a Flipper Zero key first before modifying Ubuntu login services.',
            );
            this._refresh(false);
            return;
        }

        const servicesPayload = {};
        for (const spec of PAM_SERVICE_SPECS) {
            const st = sys.services[spec.id];
            if (!st || !st.available)
                continue;
            servicesPayload[spec.id] = st.enabled;
        }
        if (toggleService && Object.prototype.hasOwnProperty.call(servicesPayload, toggleService.id))
            servicesPayload[toggleService.id] = Boolean(toggleService.enabled);

        const targetMode = mode || sys.activeMode || 'standalone';
        const targetUnplug = lockOnUnplug !== null ? Boolean(lockOnUnplug) : sys.udevUnplugLock;

        const args = [
            'apply-pam',
            '--mode',
            targetMode,
            '--services-json',
            JSON.stringify(servicesPayload),
            '--device-name',
            sys.primaryDeviceName || 'Flipper Zero',
        ];
        if (targetUnplug)
            args.push('--lock-on-unplug');

        this._runHelperAction(args, 'Applying Ubuntu login settings…', () => {
            Main.notify('Flipper Login', 'Ubuntu login settings updated!');
        });
    }

    _runHelperAction(helperArgs, progressMessage, onSuccess) {
        if (this._busy)
            return;
        const helperPath = (this._sys && this._sys.helperPath) || readSystemLoginState().helperPath;
        if (!helperPath) {
            Main.notify('Flipper Login', 'Could not locate Flipper Login helper script.');
            return;
        }

        this._busy = true;
        if (progressMessage)
            Main.notify('Flipper Login', progressMessage);

        try {
            const proc = Gio.Subprocess.new(
                ['pkexec', '/usr/bin/python3', helperPath, ...helperArgs],
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE,
            );
            proc.communicate_utf8_async(null, null, (subproc, result) => {
                this._busy = false;
                try {
                    const [, stdout, stderr] = subproc.communicate_utf8_finish(result);
                    const exitCode = subproc.get_exit_status();
                    const lines = (stdout || '').trim().split('\n').filter(Boolean);
                    let parsed = null;
                    if (lines.length > 0) {
                        try {
                            parsed = JSON.parse(lines[lines.length - 1]);
                        } catch {
                            parsed = null;
                        }
                    }

                    if (exitCode === 0 && parsed) {
                        onSuccess(parsed);
                    } else if (exitCode === 126 || exitCode === 127) {
                        Main.notify('Flipper Login', 'Administrator authentication cancelled.');
                    } else {
                        const errMsg = (parsed && parsed.error) || (stderr || '').trim() || `Exit code ${exitCode}`;
                        Main.notify('Flipper Login Error', errMsg);
                    }
                } catch (err) {
                    Main.notify('Flipper Login Error', `${err}`);
                }
                this._refresh(false);
            });
        } catch (err) {
            this._busy = false;
            Main.notify('Flipper Login Error', `${err}`);
            this._refresh(false);
        }
    }

    // ── Settings Signals, Polling & Live Refresh ──

    _connectSettings() {
        const keys = [
            'theme',
            'show-status-label',
            'hide-when-disconnected',
            'notify-on-change',
            'session-unplug-lock',
            'poll-interval',
        ];
        for (const key of keys) {
            const id = this._settings.connect(`changed::${key}`, () => {
                if (key === 'poll-interval') {
                    this._restartPolling();
                } else if (key === 'session-unplug-lock') {
                    const enabled = this._settings.get_boolean('session-unplug-lock');
                    if (!enabled)
                        this._cancelPendingUnplugLock();
                }
                this._syncToSharedJson();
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
        this._flipper = flipper;
        this._sys = sys;

        const prevMode = this._lastMode;
        const modeChanged = prevMode !== null && prevMode !== flipper.mode;

        const isConnected = flipper.mode !== DeviceMode.DISCONNECTED;
        if (isConnected) {
            this._wasEverConnected = true;
            this._cancelPendingUnplugLock();
        }

        // Visibility
        const hideOffline = this._settings.get_boolean('hide-when-disconnected');
        this.visible = !(hideOffline && !isConnected);

        // Top-bar dot & header card
        this._dot.remove_style_class_name('flipper-dot-ready');
        this._dot.remove_style_class_name('flipper-dot-normal');
        this._dot.remove_style_class_name('flipper-dot-offline');

        this._statusBadge.remove_style_class_name('flipper-badge-ready');
        this._statusBadge.remove_style_class_name('flipper-badge-normal');
        this._statusBadge.remove_style_class_name('flipper-badge-offline');

        const friendlyName = (flipper.displayName && flipper.displayName !== 'U2F Token')
            ? flipper.displayName
            : (sys.primaryDeviceName || 'Flipper Zero');

        let shortLabel = '';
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

        // Update all full-parity submenus
        this._updatingMenu = true;
        try {
            this._installDepsItem.visible = !sys.prerequisitesReady;
            this._fixPolkitItem.visible = sys.polkitNeedsFix;

            const modeShort = {
                standalone: 'Flipper Only',
                sufficient: 'Password Fallback',
                required: 'Two-Factor (2FA)',
            };
            const modeDisplay = sys.hasAnyEnabled
                ? (modeShort[sys.activeMode] || sys.activeMode)
                : 'Not Active';
            this._modeSubmenu.label.text = `Mode: ${modeDisplay}`;
            for (const m of AUTH_MODES) {
                const item = this._modeItems[m.id];
                item.setOrnament(
                    sys.activeMode === m.id
                        ? PopupMenu.Ornament.DOT
                        : PopupMenu.Ornament.NONE,
                );
                item.setSensitive(sys.prerequisitesReady && sys.keyCount > 0 && !this._busy);
            }

            const activeList = sys.enabledServices.length > 0
                ? sys.enabledServices.join(', ')
                : 'None';
            this._servicesSubmenu.label.text = `Ubuntu Login (${activeList})`;
            const canToggleServices = sys.prerequisitesReady && sys.keyCount > 0 && !this._busy;
            for (const spec of PAM_SERVICE_SPECS) {
                const sw = this._serviceSwitches[spec.id];
                const st = sys.services[spec.id];
                sw.setToggleState(Boolean(st && st.enabled));
                sw.setSensitive(Boolean(st && st.available && canToggleServices));
            }

            const keyWord = sys.keyCount === 1 ? '1 key' : `${sys.keyCount} keys`;
            this._keysSubmenu.label.text = `Flipper Keys (${keyWord})`;
            const keysSig = JSON.stringify({
                ready: sys.prerequisitesReady,
                busy: this._busy,
                pendingRemove: this._pendingRemoveKeyId,
                mode: flipper.mode,
                keys: sys.keys.map(k => [k.keyId, k.label]),
            });
            if (keysSig !== this._lastKeysSignature) {
                this._lastKeysSignature = keysSig;
                this._rebuildKeysSubmenu(sys, flipper);
            }

            this._udevUnplugSwitch.setToggleState(sys.udevUnplugLock);
            this._udevUnplugSwitch.setSensitive(canToggleServices);
            this._sessionUnplugSwitch.setToggleState(
                this._settings.get_boolean('session-unplug-lock'),
            );

            const currentTheme = this._settings.get_string('theme');
            for (const opt of THEME_OPTIONS) {
                this._themeItems[opt.id].setOrnament(
                    currentTheme === opt.id
                        ? PopupMenu.Ornament.DOT
                        : PopupMenu.Ornament.NONE,
                );
            }
            this._restoreAllItem.setSensitive(sys.hasAnyEnabled && !this._busy);
            if (!this._pendingRestoreConfirm)
                this._restoreAllItem.label.text = 'Restore Default Ubuntu Login';
        } finally {
            this._updatingMenu = false;
        }

        // Transitions & unplug auto-lock
        if (allowTransitionEffects && modeChanged) {
            const notify = this._settings.get_boolean('notify-on-change');
            if (flipper.mode === DeviceMode.U2F_READY && notify) {
                Main.notify(
                    'Flipper Login',
                    `${friendlyName} is in U2F mode and ready to unlock Ubuntu.`,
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

    async _launchApp() {
        const desktopIds = [
            'io.github.grouvya.FlipperLogin.desktop',
            'flipper-login.desktop',
            'flipper-login_flipper-login.desktop',
        ];
        let DesktopAppInfo = null;
        try {
            const GioUnix = (await import('gi://GioUnix')).default;
            DesktopAppInfo = GioUnix?.DesktopAppInfo ?? null;
        } catch {
            DesktopAppInfo = Gio.DesktopAppInfo;
        }
        if (DesktopAppInfo) {
            for (const desktopId of desktopIds) {
                const appInfo = DesktopAppInfo.new(desktopId);
                if (appInfo) {
                    try {
                        appInfo.launch([], null);
                        return;
                    } catch {
                        // Try next launcher
                    }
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
        if (this._fileMonitorId && this._fileMonitor) {
            this._fileMonitor.disconnect(this._fileMonitorId);
            this._fileMonitor.cancel();
            this._fileMonitorId = 0;
            this._fileMonitor = null;
        }
        for (const entry of this._sysMonitors) {
            entry.mon.disconnect(entry.id);
            entry.mon.cancel();
        }
        this._sysMonitors = [];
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
