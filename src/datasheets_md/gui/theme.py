"""Obsidian Kinetic, the datasheets.md design system, in Qt: the colours, the fonts, the icons and one stylesheet.

The values are the system's tokens (--ok-*); the website uses the same ones.
"""
import json
import re
from functools import cache
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPalette, QPixmap

ASSETS = Path(__file__).with_name("assets")

C = {
    "lowest": "#0c0e12", "surface": "#111318", "low": "#1a1c20", "container": "#1e2024",
    "high": "#282a2e", "highest": "#333539", "bright": "#37393e",
    "on": "#e2e2e8", "variant": "#c2c6d6",
    "strong": "rgba(255,255,255,.95)", "body": "rgba(255,255,255,.72)", "secondary": "rgba(255,255,255,.6)",
    "tertiary": "rgba(255,255,255,.5)",
    "hairline": "rgba(255,255,255,.06)", "hairline_strong": "rgba(255,255,255,.12)",
    "primary": "#3b82f6", "primary_strong": "#2563eb", "primary_soft": "#adc6ff", "secondary_blue": "#60a5fa",
    "azure": "#a4c9ff", "amber": "#ffb95f", "danger": "#ff7a7a", "green": "#65d39a",
    "selected": "rgba(59,130,246,.16)",
}
DISPLAY, BODY, MONO, ICONS = "Space Grotesk", "Inter", "JetBrains Mono", "Material Design Icons"
# A card's light leak (.ok-bento::before: --ok-glow-primary at 60%): rgba(37,99,235,.13) over the card colour,
# fading out from the top centre. Qt gradients cannot blend over the background, so the first stop is pre-mixed;
# in a widget's bounding box the circle stretches into the CSS ellipse.
LEAK = ("qradialgradient(cx:0.5, cy:0, radius:0.9, fx:0.5, fy:0, stop:0 #1f293e, stop:0.7 #1e2024, "
        "stop:1 #1e2024)")
CTA = "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #60a5fa, stop:1 #2563eb)"


def load_fonts():
    for path in sorted(ASSETS.glob("*.ttf")):
        QFontDatabase.addApplicationFont(str(path))


@cache
def _codes():
    return json.loads((ASSETS / "icons.json").read_text())


def glyph(name):
    return chr(_codes()[name])


def colour(value):
    """A token as a QColor, which does not read CSS's rgba() and would turn it black."""
    m = re.fullmatch(r"rgba\((\d+),(\d+),(\d+),([\d.]+)\)", value)
    return QColor(int(m[1]), int(m[2]), int(m[3]), round(float(m[4]) * 255)) if m else QColor(value)


def icon(name, color=C["azure"], size=20):
    """An icon from the icon font, drawn at twice the size so it stays sharp on a HiDPI screen."""
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    font = QFont(ICONS)
    font.setPixelSize(size * 2)
    painter.setFont(font)
    painter.setPen(colour(color))
    painter.drawText(QRectF(0, 0, size * 2, size * 2), Qt.AlignCenter, glyph(name))
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)


def palette():
    p = QPalette()
    for role, value in ((QPalette.Window, C["surface"]), (QPalette.Base, C["lowest"]),
                        (QPalette.AlternateBase, C["low"]), (QPalette.Button, C["container"]),
                        (QPalette.Text, C["on"]), (QPalette.WindowText, C["on"]), (QPalette.ButtonText, C["on"]),
                        (QPalette.Highlight, C["primary"]), (QPalette.HighlightedText, "#ffffff"),
                        (QPalette.ToolTipBase, C["high"]), (QPalette.ToolTipText, C["on"]),
                        (QPalette.PlaceholderText, "#8c909f"), (QPalette.Link, C["primary_soft"])):
        p.setColor(role, QColor(value))
    return p


STYLE = f"""
* {{ font-family: "{BODY}"; font-size: 12px; color: {C['on']}; outline: none; }}
QMainWindow, QDialog, QWidget#Page {{ background: {C['surface']}; }}
QToolTip {{ background: {C['high']}; color: {C['on']}; border: 1px solid {C['hairline_strong']};
            border-radius: 8px; padding: 6px 8px; }}

QMenuBar {{ background: {C['lowest']}; padding: 1px 5px; }}
QFrame#TitleBar {{ background: {C['lowest']}; }}
QFrame#TitleBar QMenuBar {{ background: transparent; padding: 0; }}
QPushButton[kind="caption"] {{ font-family: "Segoe MDL2 Assets", "Segoe Fluent Icons"; font-size: 10px; border: 0;
                               border-radius: 0; padding: 0; min-height: 0; color: {C['variant']}; background: transparent; }}
QPushButton[kind="caption"]:hover, QPushButton[kind="caption"][hot="true"] {{ background: {C['high']}; color: {C['strong']}; }}
QPushButton#Close:hover {{ background: #c42b1c; color: #ffffff; }}
QMenuBar::item {{ background: transparent; color: {C['body']}; padding: 4px 8px; border-radius: 6px; }}
QMenuBar::item:selected {{ background: {C['high']}; color: {C['strong']}; }}
QMenu {{ background: {C['container']}; border: 1px solid {C['hairline_strong']}; border-radius: 12px; padding: 6px; }}
QMenu::item {{ padding: 5px 24px 5px 10px; border-radius: 6px; }}
QMenu::item:selected {{ background: {C['selected']}; }}
QMenu::item:disabled {{ color: {C['tertiary']}; }}
QMenu::separator {{ height: 1px; background: {C['hairline']}; margin: 6px 4px; }}
QMenu::indicator {{ width: 14px; height: 14px; left: 6px; }}

QLabel {{ background: transparent; }}
QLabel[role="h1"] {{ font-family: "{DISPLAY}"; font-size: 32px; font-weight: 700; color: {C['strong']}; }}
QLabel[role="h2"] {{ font-family: "{DISPLAY}"; font-size: 26px; font-weight: 700; color: {C['strong']}; }}
QLabel[role="h3"] {{ font-family: "{DISPLAY}"; font-size: 18px; font-weight: 700; color: {C['strong']}; }}
QLabel[role="title"] {{ font-family: "{DISPLAY}"; font-size: 12px; font-weight: 600; color: {C['strong']}; }}
QLabel[role="lead"] {{ font-size: 13px; color: {C['body']}; }}
QLabel[role="muted"] {{ font-size: 11px; color: {C['secondary']}; }}
QLabel[role="eyebrow"] {{ font-family: "{DISPLAY}"; font-size: 10px; font-weight: 600; color: {C['secondary']}; }}
QLabel[role="mono"] {{ font-family: "{MONO}"; font-size: 12px; font-weight: 500; color: {C['strong']}; }}
QLabel[role="kbd"] {{ font-family: "{MONO}"; font-size: 10px; color: {C['variant']}; background: {C['surface']};
                      border: 1px solid {C['hairline_strong']}; border-radius: 6px; padding: 1px 5px; }}
QLabel[role="glyph"] {{ font-family: "{ICONS}"; font-size: 16px; color: {C['azure']}; }}
QLabel[role="avatar"] {{ font-family: "{DISPLAY}"; font-size: 10px; font-weight: 600; color: {C['primary_soft']};
                         background: {C['highest']}; border-radius: 16px; }}
QLabel[role="count"] {{ font-family: "{DISPLAY}"; font-size: 10px; font-weight: 600; color: #ffffff;
                        background: {C['primary_strong']}; border-radius: 7px; padding: 0 6px; }}
QLabel[badge] {{ font-family: "{ICONS}"; font-size: 12px; border-radius: 4px; qproperty-alignment: AlignCenter; }}
QLabel[badge="mod"] {{ background: rgba(245,158,11,.16); color: {C['amber']}; }}
QLabel[badge="add"] {{ background: rgba(34,197,94,.16); color: {C['green']}; }}
QLabel[badge="del"], QLabel[badge="conflict"] {{ background: rgba(255,122,122,.16); color: {C['danger']}; }}
QLabel[badge="warn"] {{ background: rgba(245,158,11,.16); color: {C['amber']}; }}
QLabel[badge="info"] {{ background: rgba(164,201,255,.14); color: {C['azure']}; }}

QPushButton {{ font-family: "{DISPLAY}"; font-size: 12px; font-weight: 500; color: {C['variant']};
               background: transparent; border: 1px solid {C['hairline_strong']}; border-radius: 12px;
               min-height: 25px; padding: 0 12px; }}
QPushButton:hover {{ background: {C['high']}; color: {C['strong']}; }}
QPushButton:disabled {{ color: {C['tertiary']}; border-color: {C['hairline']}; }}
QPushButton[kind="primary"] {{ background: {CTA}; border: 0; color: #ffffff; font-weight: 600; font-size: 12px;
                               min-height: 25px; border-radius: 12px; padding: 0 14px; }}
QPushButton[kind="primary"]:hover {{ background: {C['primary_strong']}; }}
QPushButton[kind="primary"]:disabled {{ background: {C['high']}; color: {C['tertiary']}; }}
QPushButton[kind="tab"] {{ border: 0; border-bottom: 2px solid transparent; border-radius: 0; min-height: 28px;
                           font-size: 12px; font-weight: 600; color: {C['secondary']}; }}
QPushButton[kind="tab"]:hover {{ background: {C['container']}; }}
QPushButton[kind="tab"]:checked {{ border-bottom-color: {C['primary']}; color: {C['strong']}; }}
QPushButton#History {{ border-left: 1px solid {C['hairline_strong']}; }}
QPushButton[kind="segment"] {{ border: 0; border-right: 1px solid {C['hairline']}; border-radius: 0;
                               min-height: 0; padding: 0; text-align: left; }}
QPushButton[kind="segment"]:hover, QPushButton[kind="segment"][open="true"] {{ background: {C['container']}; }}
QPushButton[kind="action"] {{ border: 1px solid {C['hairline']}; border-radius: 12px; background: {C['container']};
                              color: {C['strong']}; font-size: 13px; font-weight: 600; min-height: 52px;
                              padding: 0 16px; text-align: left; }}
QPushButton[kind="action"]:hover {{ border-color: rgba(96,165,250,.35); }}
QPushButton[kind="action"][primary="true"] {{ background: {CTA}; border: 0; color: #ffffff; }}
QPushButton[kind="action"]:disabled {{ color: {C['tertiary']}; }}
QPushButton[kind="avatar"] {{ border: 0; border-radius: 12px; min-height: 25px; max-height: 25px; min-width: 25px;
                              max-width: 25px; padding: 0; background: {C['highest']}; color: {C['primary_soft']};
                              font-weight: 600; font-size: 10px; }}
QPushButton[kind="icon"] {{ min-width: 25px; max-width: 25px; min-height: 25px; max-height: 25px; padding: 0;
                            border-radius: 12px; }}
QPushButton[kind="close"] {{ min-width: 25px; max-width: 25px; padding: 0; border: 0; border-radius: 6px; }}
QPushButton[kind="link"] {{ border: 0; padding: 0; min-height: 0; color: {C['primary_soft']}; font-family: "{BODY}"; }}
QPushButton[kind="link"]:hover {{ background: transparent; color: #ffffff; }}

QLineEdit, QPlainTextEdit[role="field"] {{ background: {C['lowest']}; border: 1px solid {C['hairline_strong']};
                                           border-radius: 6px; padding: 3px 8px; color: {C['strong']};
                                           selection-background-color: {C['primary']}; }}
QLineEdit {{ min-height: 18px; }}
QLineEdit:focus, QPlainTextEdit[role="field"]:focus {{ border-color: {C['primary']}; }}
QLineEdit:disabled, QPlainTextEdit[role="field"]:disabled {{ border-color: {C['hairline']}; }}
QLineEdit[pill="true"] {{ border-radius: 12px; padding-left: 6px; }}

QCheckBox {{ spacing: 8px; color: {C['strong']}; font-size: 12px; }}
QCheckBox::indicator {{ width: 14px; height: 14px; border-radius: 4px; border: 1px solid {C['hairline_strong']};
                        background: {C['lowest']}; }}
QCheckBox::indicator:checked {{ background: {C['primary']}; border-color: {C['primary']}; }}

QFrame#Toolbar {{ background: {C['low']}; border-bottom: 1px solid {C['hairline']}; }}
QFrame#Sidebar {{ background: {C['low']}; border-right: 1px solid {C['hairline']}; }}
QFrame#Tabs {{ border-bottom: 1px solid {C['hairline_strong']}; }}
QFrame[card="true"] {{ background: {LEAK}; border-radius: 12px; }}
QFrame[card="panel"] {{ background: {LEAK}; border: 1px solid {C['hairline']}; border-radius: 12px; }}
QFrame#CommitBox {{ background: {C['container']}; border-top: 1px solid {C['hairline_strong']}; }}
QFrame[card="tip"] {{ background: rgba(59,130,246,.06); border: 1px dashed rgba(164,201,255,.35); border-radius: 12px; }}
QFrame[rule="top"] {{ border-top: 1px solid {C['hairline']}; }}
QFrame[rule="bottom"] {{ border-bottom: 1px solid {C['hairline']}; }}
QFrame#Banner {{ background: rgba(245,158,11,.10); border-bottom: 1px solid rgba(245,158,11,.25); }}
QFrame#Banner[level="error"] {{ background: rgba(255,122,122,.10); border-bottom-color: rgba(255,122,122,.3); }}
QFrame#Popup {{ background: {C['container']}; border: 1px solid {C['hairline_strong']}; border-radius: 12px; }}

QListWidget {{ background: transparent; border: 0; padding: 0 6px; }}
QListWidget::item {{ border-radius: 6px; margin: 0; }}
QListWidget::item:hover {{ background: rgba(255,255,255,.03); }}
QListWidget::item:selected {{ background: {C['selected']}; }}
QListWidget#Nav::item {{ padding: 6px 10px; border-radius: 12px; color: {C['body']}; font-family: "{DISPLAY}";
                         font-size: 12px; font-weight: 500; }}
QListWidget#Nav::item:selected {{ background: {C['highest']}; color: {C['strong']}; }}

QPlainTextEdit#Diff, QPlainTextEdit#Log {{ background: {C['surface']}; border: 0; font-family: "{MONO}";
                                           font-size: 12px; color: {C['variant']};
                                           selection-background-color: rgba(59,130,246,.35); }}
QPlainTextEdit#Log {{ background: {C['lowest']}; border: 1px solid {C['hairline']}; border-radius: 12px; padding: 8px; }}

QScrollArea {{ background: transparent; border: 0; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle {{ background: {C['highest']}; border-radius: 3px; min-height: 30px; min-width: 30px; }}
QScrollBar::handle:hover {{ background: {C['bright']}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none;
                                                                                       width: 0; height: 0; }}
QStatusBar {{ background: {C['lowest']}; color: {C['secondary']}; border-top: 1px solid {C['hairline']}; }}
QStatusBar QLabel {{ color: {C['secondary']}; font-size: 12px; }}
QProgressBar {{ background: {C['high']}; border: 0; border-radius: 2px; max-height: 4px; }}
QProgressBar::chunk {{ background: {C['primary']}; border-radius: 2px; }}
QSplitter::handle {{ background: {C['hairline']}; }}
"""
# Qt reads an rgba() alpha as 0-255; the tokens are CSS's 0-1.
STYLE = re.sub(r"rgba\((\d+),\s*(\d+),\s*(\d+),\s*([\d.]+)\)",
               lambda m: f"rgba({m[1]},{m[2]},{m[3]},{round(float(m[4]) * 255)})", STYLE)
