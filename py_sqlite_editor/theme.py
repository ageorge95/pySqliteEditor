"""Light / dark palettes for the Fusion style."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette

THEMES = ('System', 'Light', 'Dark')

_LIGHT = {
    QPalette.Window: '#f3f3f3', QPalette.WindowText: '#1f1f1f',
    QPalette.Base: '#ffffff', QPalette.AlternateBase: '#f5f7fa',
    QPalette.ToolTipBase: '#ffffff', QPalette.ToolTipText: '#1f1f1f',
    QPalette.PlaceholderText: '#8a8a8a', QPalette.Text: '#1f1f1f',
    QPalette.Button: '#fbfbfb', QPalette.ButtonText: '#1f1f1f', QPalette.BrightText: '#d32f2f',
    QPalette.Light: '#ffffff', QPalette.Midlight: '#eaeaea', QPalette.Mid: '#c8c8c8',
    QPalette.Dark: '#a0a0a0', QPalette.Shadow: '#707070',
    QPalette.Highlight: '#2f6fd6', QPalette.HighlightedText: '#ffffff', QPalette.Link: '#1a5fb4',
}
_LIGHT_DISABLED = '#a0a0a0'

_DARK = {
    QPalette.Window: '#2b2d30', QPalette.WindowText: '#dfe1e5',
    QPalette.Base: '#1e1f22', QPalette.AlternateBase: '#26282c',
    QPalette.ToolTipBase: '#3c3f41', QPalette.ToolTipText: '#dfe1e5',
    QPalette.PlaceholderText: '#7f838a', QPalette.Text: '#dfe1e5',
    QPalette.Button: '#393b40', QPalette.ButtonText: '#dfe1e5', QPalette.BrightText: '#ff6b68',
    QPalette.Light: '#4e5157', QPalette.Midlight: '#43454a', QPalette.Mid: '#3c3f44',
    QPalette.Dark: '#1e1f22', QPalette.Shadow: '#121314',
    QPalette.Highlight: '#2e5fb8', QPalette.HighlightedText: '#ffffff', QPalette.Link: '#589df6',
}
_DARK_DISABLED = '#6f737a'


def _palette(colors, disabled):
    palette = QPalette()
    for role, color in colors.items():
        palette.setColor(role, QColor(color))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        palette.setColor(QPalette.Disabled, role, QColor(disabled))
    return palette


def apply_theme(app, theme):
    """Apply 'System', 'Light' or 'Dark' to the whole application."""
    app.setStyle('Fusion')
    hints = QGuiApplication.styleHints()
    if hasattr(hints, 'setColorScheme'):  # Qt 6.8+: also switches the native title bar
        scheme = {'Light': Qt.ColorScheme.Light, 'Dark': Qt.ColorScheme.Dark}.get(theme, Qt.ColorScheme.Unknown)
        hints.setColorScheme(scheme)
    if theme == 'System':
        dark = hasattr(hints, 'colorScheme') and hints.colorScheme() == Qt.ColorScheme.Dark
    else:
        dark = theme == 'Dark'
    app.setPalette(_palette(_DARK, _DARK_DISABLED) if dark else _palette(_LIGHT, _LIGHT_DISABLED))


def is_dark():
    return QGuiApplication.palette().color(QPalette.Base).lightness() < 128
