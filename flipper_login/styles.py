"""Custom CSS styling for Flipper Login (Libadwaita-native with Flipper Zero orange accents)."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk

APP_CSS = """
.flipper-hero-card {
    border-radius: 14px;
    padding: 18px 20px;
    border: 1px solid alpha(@window_fg_color, 0.10);
    background: alpha(@card_bg_color, 0.95);
}

.flipper-hero-ready {
    border: 1px solid alpha(#2ec27e, 0.55);
    background: linear-gradient(135deg, alpha(#2ec27e, 0.10), alpha(@card_bg_color, 0.96));
}

.flipper-hero-normal {
    border: 1px solid alpha(#ff8200, 0.60);
    background: linear-gradient(135deg, alpha(#ff8200, 0.12), alpha(@card_bg_color, 0.96));
}

.flipper-hero-disconnected {
    border: 1px solid alpha(@window_fg_color, 0.10);
}

.status-pill {
    border-radius: 999px;
    padding: 4px 12px;
    font-size: 12px;
    font-weight: 700;
}

.status-pill-ready {
    background-color: alpha(#2ec27e, 0.18);
    color: #26a269;
}

.status-pill-normal {
    background-color: alpha(#ff8200, 0.18);
    color: #d96b00;
}

.status-pill-offline {
    background-color: alpha(@window_fg_color, 0.10);
    color: alpha(@window_fg_color, 0.72);
}

.recommended-pill {
    border-radius: 999px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 700;
    background-color: alpha(#ff8200, 0.16);
    color: #d96b00;
}

.flipper-accent-btn {
    background-color: #ff8200;
    color: #ffffff;
    font-weight: 700;
}

.flipper-accent-btn:hover {
    background-color: #e67300;
}

.flipper-accent-btn:disabled {
    background-color: alpha(#ff8200, 0.35);
    color: alpha(#ffffff, 0.75);
}

.step-kbd {
    border-radius: 6px;
    padding: 2px 8px;
    font-size: 12px;
    font-weight: 700;
    background-color: alpha(@window_fg_color, 0.08);
    border: 1px solid alpha(@window_fg_color, 0.12);
}

.prereq-banner {
    border-radius: 12px;
    padding: 14px 16px;
    border: 1px solid alpha(#e5a50a, 0.55);
    background-color: alpha(#e5a50a, 0.10);
}

.apply-bar {
    padding: 12px 18px;
    border-top: 1px solid alpha(@window_fg_color, 0.12);
    background-color: @headerbar_bg_color;
}

.mono-code {
    font-family: monospace;
    font-size: 12px;
}

.device-icon-badge {
    border-radius: 12px;
    padding: 10px;
    background-color: alpha(#ff8200, 0.14);
}
"""


def install_css() -> None:
    provider = Gtk.CssProvider()
    provider.load_from_data(APP_CSS.encode("utf-8"))
    display = Gdk.Display.get_default()
    if display is not None:
        Gtk.StyleContext.add_provider_for_display(
            display,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
