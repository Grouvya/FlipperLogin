// Libadwaita preferences window for Flipper Login GNOME Shell Extension (GNOME 46–50)
// Directly synced over D-Bus GSettings with both the top-bar extension and the GTK4 desktop app.

import Adw from 'gi://Adw';
import Gio from 'gi://Gio';
import Gtk from 'gi://Gtk';

import {ExtensionPreferences} from 'resource:///org/gnome/Shell/Extensions/js/extensions/prefs.js';
import {readSystemLoginState, saveSharedSettingsJson} from './detector.js';

const THEMES = ['system', 'light', 'dark'];

export default class FlipperLoginPreferences extends ExtensionPreferences {
    fillPreferencesWindow(window) {
        const settings = this.getSettings();

        const syncJson = () => {
            saveSharedSettingsJson({
                theme: settings.get_string('theme'),
                show_status_label: settings.get_boolean('show-status-label'),
                hide_when_disconnected: settings.get_boolean('hide-when-disconnected'),
                notify_on_change: settings.get_boolean('notify-on-change'),
                session_unplug_lock: settings.get_boolean('session-unplug-lock'),
                poll_interval: settings.get_int('poll-interval'),
            });
        };

        const page = new Adw.PreferencesPage({
            title: 'Flipper Login',
            icon_name: 'security-high-symbolic',
        });

        // Live Ubuntu Login Status group (reflects system PAM + udev state synced with app)
        const sys = readSystemLoginState();
        const modeLabels = {
            standalone: 'Flipper Only (Standalone — No Password Fallback)',
            sufficient: 'Password Fallback (Flipper OR Password)',
            required: 'Two-Factor (Password AND Flipper)',
        };
        const statusGroup = new Adw.PreferencesGroup({
            title: 'Synced Ubuntu Login Status',
            description: 'Live PAM & hardware state shared with the Flipper Login desktop app and top-bar menu.',
        });

        const modeRow = new Adw.ActionRow({
            title: 'Authentication Mode',
            subtitle: sys.hasAnyEnabled
                ? (modeLabels[sys.activeMode] || sys.activeMode)
                : 'Not enabled yet (configure from the top-bar menu or Flipper Login app)',
        });
        statusGroup.add(modeRow);

        const svcRow = new Adw.ActionRow({
            title: 'Protected Services & Keys',
            subtitle: `${sys.enabledServices.length > 0 ? sys.enabledServices.join(', ') : 'None'} · ${sys.keyCount} registered key(s) · System udev unplug lock: ${sys.udevUnplugLock ? 'ON' : 'OFF'}`,
        });
        statusGroup.add(svcRow);

        page.add(statusGroup);

        // Appearance group (live D-Bus GSettings sync with Desktop App)
        const appearanceGroup = new Adw.PreferencesGroup({
            title: 'Appearance & Top Bar',
            description: 'Synchronized live over GSettings with the Flipper Login desktop app.',
        });

        const themeModel = Gtk.StringList.new(['System', 'Light', 'Dark']);
        const themeRow = new Adw.ComboRow({
            title: 'App Theme',
            subtitle: 'Updates the Flipper Login GTK4 desktop app instantaneously.',
            model: themeModel,
        });
        const currentThemeIdx = Math.max(0, THEMES.indexOf(settings.get_string('theme')));
        themeRow.set_selected(currentThemeIdx);
        themeRow.connect('notify::selected', () => {
            const idx = themeRow.get_selected();
            const val = THEMES[idx] || 'system';
            if (settings.get_string('theme') !== val) {
                settings.set_string('theme', val);
                syncJson();
            }
        });
        settings.connect('changed::theme', () => {
            const idx = Math.max(0, THEMES.indexOf(settings.get_string('theme')));
            if (themeRow.get_selected() !== idx)
                themeRow.set_selected(idx);
        });
        appearanceGroup.add(themeRow);

        const showLabelRow = new Adw.SwitchRow({
            title: 'Show Status Text',
            subtitle: 'Display U2F Ready / Open U2F / Offline next to the top-bar icon.',
        });
        settings.bind('show-status-label', showLabelRow, 'active', Gio.SettingsBindFlags.DEFAULT);
        appearanceGroup.add(showLabelRow);

        const hideOfflineRow = new Adw.SwitchRow({
            title: 'Hide When Disconnected',
            subtitle: 'Only show the top-bar indicator while a Flipper Zero is plugged in.',
        });
        settings.bind('hide-when-disconnected', hideOfflineRow, 'active', Gio.SettingsBindFlags.DEFAULT);
        appearanceGroup.add(hideOfflineRow);

        const pollRow = new Adw.SpinRow({
            title: 'USB Check Interval (Seconds)',
            subtitle: 'How frequently both the extension and app poll Flipper Zero USB status.',
            adjustment: new Gtk.Adjustment({
                lower: 1,
                upper: 10,
                step_increment: 1,
                page_increment: 1,
                value: settings.get_int('poll-interval'),
            }),
        });
        settings.bind('poll-interval', pollRow, 'value', Gio.SettingsBindFlags.DEFAULT);
        appearanceGroup.add(pollRow);

        page.add(appearanceGroup);

        // Security & Notifications group
        const behaviorGroup = new Adw.PreferencesGroup({
            title: 'Security & Notifications',
            description: 'React automatically when your Flipper Zero is plugged in or removed.',
        });

        const unplugLockRow = new Adw.SwitchRow({
            title: 'Lock Screen on Unplug (GNOME Session)',
            subtitle: 'Lock the GNOME session 4 seconds after unplugging your Flipper Zero (debounced).',
        });
        settings.bind('session-unplug-lock', unplugLockRow, 'active', Gio.SettingsBindFlags.DEFAULT);
        behaviorGroup.add(unplugLockRow);

        const notifyRow = new Adw.SwitchRow({
            title: 'Desktop Notifications',
            subtitle: 'Show a notification when your Flipper Zero enters U2F mode or disconnects.',
        });
        settings.bind('notify-on-change', notifyRow, 'active', Gio.SettingsBindFlags.DEFAULT);
        behaviorGroup.add(notifyRow);

        page.add(behaviorGroup);
        window.add(page);

        // Mirror every GSettings change to shared JSON backup
        for (const key of [
            'theme',
            'show-status-label',
            'hide-when-disconnected',
            'notify-on-change',
            'session-unplug-lock',
            'poll-interval',
        ]) {
            settings.connect(`changed::${key}`, syncJson);
        }
    }
}
