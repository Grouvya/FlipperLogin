// Libadwaita preferences window for Flipper Login GNOME Shell Extension (GNOME 46–50)

import Adw from 'gi://Adw';
import Gio from 'gi://Gio';
import Gtk from 'gi://Gtk';

import {ExtensionPreferences} from 'resource:///org/gnome/Shell/Extensions/js/extensions/prefs.js';

export default class FlipperLoginPreferences extends ExtensionPreferences {
    fillPreferencesWindow(window) {
        const settings = this.getSettings();

        const page = new Adw.PreferencesPage({
            title: 'Flipper Login',
            icon_name: 'security-high-symbolic',
        });

        // Appearance group
        const appearanceGroup = new Adw.PreferencesGroup({
            title: 'Top Bar Indicator',
            description: 'Customize how Flipper Login appears in the GNOME top bar.',
        });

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
            subtitle: 'How frequently to check sysfs for Flipper Zero connection changes.',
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
            title: 'Lock Screen on Unplug',
            subtitle: 'Lock the GNOME session 3 seconds after unplugging your Flipper Zero (safe while switching to U2F mode).',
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
    }
}
