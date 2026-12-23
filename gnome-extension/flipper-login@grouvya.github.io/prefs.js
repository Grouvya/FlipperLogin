// Libadwaita preferences window for Flipper Login GNOME Shell Extension (GNOME 46–50)
// Synced bidirectionally with the Flipper Login desktop app (~/.config/flipper-login/settings.json).

import Adw from 'gi://Adw';
import Gio from 'gi://Gio';
import Gtk from 'gi://Gtk';

import {ExtensionPreferences} from 'resource:///org/gnome/Shell/Extensions/js/extensions/prefs.js';
import {loadSharedSettingsJson, saveSharedSettingsJson} from './detector.js';

const THEMES = ['system', 'light', 'dark'];

export default class FlipperLoginPreferences extends ExtensionPreferences {
    fillPreferencesWindow(window) {
        const settings = this.getSettings();

        // Pull latest shared settings written by the GTK4 desktop app first
        const shared = loadSharedSettingsJson();
        if (shared) {
            if (typeof shared.theme === 'string' && THEMES.includes(shared.theme) &&
                settings.get_string('theme') !== shared.theme)
                settings.set_string('theme', shared.theme);
            if (typeof shared.show_status_label === 'boolean' &&
                settings.get_boolean('show-status-label') !== shared.show_status_label)
                settings.set_boolean('show-status-label', shared.show_status_label);
            if (typeof shared.hide_when_disconnected === 'boolean' &&
                settings.get_boolean('hide-when-disconnected') !== shared.hide_when_disconnected)
                settings.set_boolean('hide-when-disconnected', shared.hide_when_disconnected);
            if (typeof shared.notify_on_change === 'boolean' &&
                settings.get_boolean('notify-on-change') !== shared.notify_on_change)
                settings.set_boolean('notify-on-change', shared.notify_on_change);
            if (typeof shared.session_unplug_lock === 'boolean' &&
                settings.get_boolean('session-unplug-lock') !== shared.session_unplug_lock)
                settings.set_boolean('session-unplug-lock', shared.session_unplug_lock);
            if (typeof shared.poll_interval === 'number') {
                const clamped = Math.max(1, Math.min(10, Math.round(shared.poll_interval)));
                if (settings.get_int('poll-interval') !== clamped)
                    settings.set_int('poll-interval', clamped);
            }
        }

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

        // Appearance group (synced with Desktop App)
        const appearanceGroup = new Adw.PreferencesGroup({
            title: 'Appearance & Top Bar',
            description: 'Automatically synchronized with the Flipper Login desktop app.',
        });

        const themeModel = Gtk.StringList.new(['System', 'Light', 'Dark']);
        const themeRow = new Adw.ComboRow({
            title: 'App Theme',
            subtitle: 'Synced with the Flipper Login GTK4 desktop app.',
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

        // Mirror every GSettings change to shared JSON so the GTK4 app updates immediately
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
