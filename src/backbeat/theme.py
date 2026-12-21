"""Dark and light colours for the whole app."""

from __future__ import annotations

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

_STYLE = """
QLineEdit#fieldEdit[staged="true"] {
    border: 1px solid #ffb020;
    background: rgba(255, 176, 32, 40);
}
QTableView { gridline-color: palette(mid); }
QGroupBox { font-weight: bold; margin-top: 1.2em; }
QGroupBox::title { subcontrol-origin: margin; left: 6px; padding: 0 3px; }
"""


def light_palette() -> QPalette:
    """Colours for light mode, whatever Windows itself uses."""
    roles = QPalette.ColorRole
    return _palette(
        {
            roles.Window: "#f3f3f3",
            roles.WindowText: "#1b1b1b",
            roles.Base: "#ffffff",
            roles.AlternateBase: "#f5f6f8",
            roles.ToolTipBase: "#ffffe8",
            roles.ToolTipText: "#1b1b1b",
            roles.PlaceholderText: "#8a8d93",
            roles.Text: "#1b1b1b",
            roles.Button: "#e9e9eb",
            roles.ButtonText: "#1b1b1b",
            roles.BrightText: "#d00000",
            roles.Light: "#ffffff",
            roles.Midlight: "#e3e3e3",
            roles.Mid: "#c4c4c4",
            roles.Dark: "#9a9a9a",
            roles.Shadow: "#5a5a5a",
            roles.Highlight: "#3d6fd8",
            roles.HighlightedText: "#ffffff",
            roles.Link: "#1a5fd0",
            roles.LinkVisited: "#7a3fd0",
        },
        "#a0a0a0",
    )


def dark_palette() -> QPalette:
    """Colours for dark mode."""
    roles = QPalette.ColorRole
    return _palette(
        {
            roles.Window: "#202124",
            roles.WindowText: "#e8eaed",
            roles.Base: "#17181a",
            roles.AlternateBase: "#1e1f22",
            roles.ToolTipBase: "#2b2d31",
            roles.ToolTipText: "#e8eaed",
            roles.PlaceholderText: "#8a8d93",
            roles.Text: "#e8eaed",
            roles.Button: "#2b2d31",
            roles.ButtonText: "#e8eaed",
            roles.BrightText: "#ff6b6b",
            roles.Light: "#3a3c41",
            roles.Midlight: "#313338",
            roles.Mid: "#3f4147",
            roles.Dark: "#121314",
            roles.Shadow: "#000000",
            roles.Highlight: "#3d6fd8",
            roles.HighlightedText: "#ffffff",
            roles.Link: "#7aa7ff",
            roles.LinkVisited: "#b08cff",
        },
        "#6b6e74",
    )


def _palette(colours: dict[QPalette.ColorRole, str], disabled_text: str) -> QPalette:
    palette = QPalette()
    roles = QPalette.ColorRole
    for role, colour in colours.items():
        palette.setColor(role, QColor(colour))
    disabled = QPalette.ColorGroup.Disabled
    for role in (roles.WindowText, roles.Text, roles.ButtonText):
        palette.setColor(disabled, role, QColor(disabled_text))
    return palette


def apply_theme(app: QApplication, dark: bool) -> None:
    """Use the dark or light colours everywhere."""
    app.setStyle("Fusion")
    app.setPalette(dark_palette() if dark else light_palette())
    app.setStyleSheet(_STYLE)
