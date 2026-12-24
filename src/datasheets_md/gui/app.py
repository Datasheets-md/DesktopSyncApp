"""The datasheets.md desktop app: the face of dsmd (Spec 27a 4), laid out like GitHub Desktop.

Every action calls the same `sync` function as the CLI, in a worker thread, and the activity log
shows the lines the CLI prints. No logic lives here that the CLI does not have.
"""
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import platformdirs
from PySide6.QtCore import (
    QByteArray,
    QEvent,
    QLoggingCategory,
    QPoint,
    QRectF,
    QSize,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QCursor,
    QDesktopServices,
    QFont,
    QGuiApplication,
    QIcon,
    QKeySequence,
    QPainter,
    QPalette,
    QPixmap,
    QRadialGradient,
    QTextCursor,
    QTextFormat,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMenuBar,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, __version__, auth, library, sync, update, user_dir
from ..http import ApiError, Client
from ..repo import Repo, RepoError
from . import model, open_log, theme
from .theme import C, glyph, icon

PREFS = user_dir() / "gui.json"
LOG = user_dir() / "gui.log"
APP_ID = "md.datasheets.desktop"
FROZEN = getattr(sys, "frozen", False)      # PyInstaller binary: no terminal, no venv paths
ICON = Path(__file__).with_name("icon.png")
REVEAL = {"win32": "Show in Explorer", "darwin": "Reveal in Finder"}.get(sys.platform, "Show in file manager")
BADGE_GLYPHS = {"mod": "circle-medium", "add": "plus", "del": "minus", "conflict": "alert-outline",
                "warn": "alert-outline", "info": "information-outline"}
DIFF_COLOURS = {"add": QColor(34, 197, 94, 26), "del": QColor(255, 122, 122, 26), "hunk": QColor(59, 130, 246, 20)}
RECENT = 8


def _prefs():
    try:
        return json.loads(PREFS.read_text())
    except (OSError, ValueError):
        return {}


def _save_prefs(**values):
    try:
        PREFS.parent.mkdir(parents=True, exist_ok=True)
        PREFS.write_text(json.dumps({**_prefs(), **values}, indent=2))
    except OSError:
        pass                                # remembered choices only: never block the action


def _signed_in(server):
    return auth.Credentials(server).stored() is not None or bool(os.environ.get("DSMD_TOKEN"))


def _host(server):
    return server.split("://", 1)[-1]


def _open(path_or_url):
    url = path_or_url if "://" in str(path_or_url) else QUrl.fromLocalFile(str(path_or_url))
    QDesktopServices.openUrl(QUrl(url) if isinstance(url, str) else url)


def _reveal(path):
    """Show a file selected in the file manager (its folder where the OS cannot select it)."""
    path = Path(path)
    if sys.platform == "win32" and path.exists():
        subprocess.Popen(["explorer", "/select,", str(path)])
    elif sys.platform == "darwin" and path.exists():
        subprocess.Popen(["open", "-R", str(path)])
    else:
        _open(path if path.is_dir() else path.parent)


# ----- small builders --------------------------------------------------------------------------

def label(text="", role=None, wrap=False):
    w = QLabel(text)
    if role:
        w.setProperty("role", role)
    w.setWordWrap(wrap)
    return w


def glyph_label(name, color=None, size=16):
    w = label(glyph(name), "glyph")
    w.setStyleSheet(f"color: {color or C['azure']}; font-size: {size}px;")
    w.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    return w


def button(text="", kind=None, slot=None, icon_name=None, color=None, size=16):
    b = QPushButton(text)
    if kind:
        b.setProperty("kind", kind)
    if icon_name:
        b.setIcon(icon(icon_name, color or C["variant"], size))
    b.setCursor(Qt.PointingHandCursor)
    if slot:
        b.clicked.connect(slot)
    return b


def box(direction, *items, spacing=8, margins=(0, 0, 0, 0), parent=None):
    """A layout of widgets and layouts; None is a stretch, an int a fixed gap."""
    layout = (QHBoxLayout if direction == "h" else QVBoxLayout)(parent)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    for item in items:
        if item is None:
            layout.addStretch(1)
        elif isinstance(item, int):
            layout.addSpacing(item)
        elif isinstance(item, QLayout):
            layout.addLayout(item)
        else:
            layout.addWidget(item)
    return layout


def frame(name=None, **props):
    f = QFrame()
    if name:
        f.setObjectName(name)
    for key, value in props.items():
        f.setProperty(key, value)
    return f


def page():
    w = QWidget()
    w.setObjectName("Page")
    return w


def badge(kind, tip=""):
    w = label(glyph(BADGE_GLYPHS[kind]))
    w.setProperty("badge", kind)
    w.setFixedSize(16, 16)
    w.setToolTip(tip)
    return w


def avatar(text, size=25):
    w = label(text, "avatar")
    w.setFixedSize(size, size)
    w.setAlignment(Qt.AlignCenter)
    w.setStyleSheet(f"border-radius: {size // 2}px;")
    return w


def eyebrow(text):
    return label(text.upper(), "eyebrow")


def passive(*widgets):
    """Labels drawn inside a button must not take its clicks."""
    for w in widgets:
        w.setAttribute(Qt.WA_TransparentForMouseEvents)


class Elided(QLabel):
    """A one-line label that shortens itself with an ellipsis instead of being cut off."""

    def __init__(self, text="", role=None, mode=Qt.ElideMiddle):
        super().__init__(text)
        self.mode = mode
        if role:
            self.setProperty("role", role)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def minimumSizeHint(self):
        return QSize(16, super().minimumSizeHint().height())

    def paintEvent(self, event):
        painter = QPainter(self)
        text = self.fontMetrics().elidedText(self.text(), self.mode, self.contentsRect().width())
        self.style().drawItemText(painter, self.contentsRect(), Qt.AlignLeft | Qt.AlignVCenter, self.palette(),
                                  self.isEnabled(), text, QPalette.WindowText)


class Row(QWidget):
    """A list row: an optional widget on the left, a title over a subtitle, an optional widget on the right."""

    def __init__(self, title, sub="", left=None, right=None, title_role="mono", margins=(10, 5, 10, 5)):
        super().__init__()
        self.title, self.sub = Elided(title, title_role, Qt.ElideRight), Elided(sub, "muted")
        self.sub.setVisible(bool(sub))
        row = box("h", *([left] if left else []), spacing=12, margins=margins, parent=self)
        row.addLayout(box("v", self.title, self.sub, spacing=3), 1)
        if right:
            right.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
            row.addWidget(right)
        self.setAttribute(Qt.WA_TranslucentBackground)


def add_row(listing, widget, data=None, selectable=True):
    item = QListWidgetItem(listing)
    item.setSizeHint(widget.sizeHint())
    item.setData(Qt.UserRole, data)
    if not selectable:
        item.setFlags(Qt.NoItemFlags)
    listing.setItemWidget(item, widget)
    return item


def list_widget(name=None):
    w = QListWidget()
    if name:
        w.setObjectName(name)
    w.setVerticalScrollMode(QListWidget.ScrollPerPixel)
    w.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    return w


class Banner(QFrame):
    """A one-line notice across the window, with an optional action and a close button."""

    def __init__(self):
        super().__init__()
        self.setObjectName("Banner")
        self.text = Elided("", mode=Qt.ElideRight)       # one line, whatever it says: never pushes the page down
        self.action = button("", slot=lambda: self.slot and self.slot())
        self.slot = None
        close = button("", "close", self.hide, "close", C["variant"])
        close.setToolTip("Dismiss")
        row = box("h", spacing=10, margins=(16, 4, 10, 4), parent=self)
        row.addWidget(self.text, 1)
        row.addWidget(self.action)
        row.addWidget(close)
        self.setFixedHeight(36)
        self.hide()

    def show_message(self, text, level="notice", action=None, slot=None):
        self.setProperty("level", level)
        self.style().unpolish(self)
        self.style().polish(self)
        self.text.setText(text)
        self.text.setToolTip(text)
        self.action.setText(action or "")
        self.action.setVisible(bool(action))
        self.slot = slot
        self.show()


class Segment(QPushButton):
    """A toolbar button: icon, a small caption over a value, a subtitle, and a chevron when it opens a menu."""

    def __init__(self, icon_name, width, chevron=True):
        super().__init__()
        self.setProperty("kind", "segment")
        self.setFixedWidth(width)
        self.setCursor(Qt.PointingHandCursor)
        self.caption, self.value, self.sub = eyebrow(""), label("", "title"), label("", "muted")
        self.value.setMinimumHeight(17)             # room for descenders below a 12 px line
        lead = glyph_label(icon_name)
        row = box("h", lead, spacing=10, margins=(12, 0, 10, 0), parent=self)
        row.addLayout(box("v", None, self.caption, self.value, self.sub, None, spacing=1), 1)
        passive(lead, self.caption, self.value, self.sub)
        if chevron:
            tail = glyph_label("chevron-down", C["secondary"], 14)
            row.addWidget(tail)
            passive(tail)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)    # the toolbar's full height

    def show_text(self, caption, value, sub=""):
        self.caption.setText(caption.upper())
        self.caption.setVisible(bool(caption))
        self.value.setText(value)
        self.sub.setText(sub)
        self.sub.setVisible(bool(sub))

    def set_open(self, opened):
        self.setProperty("open", opened)
        self.style().unpolish(self)
        self.style().polish(self)


class DiffView(QPlainTextEdit):
    """A unified diff with old and new line numbers, added and removed lines tinted."""

    def __init__(self):
        super().__init__()
        self.setObjectName("Diff")
        self.setReadOnly(True)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        font = QFont(theme.MONO)
        font.setPixelSize(12)
        self.setFont(font)
        self.setViewportMargins(0, 8, 0, 8)

    def show_rows(self, rows):
        sign = {"add": "+", "del": "-", "same": " "}
        lines = [f"{'':>11}  {text}" if kind == "hunk" else f"{old!s:>5} {new!s:>5}  {sign[kind]} {text}"
                 for kind, old, new, text in rows]
        self.setPlainText("\n".join(lines) or "No difference in the text.")
        selections, doc = [], self.document()
        for number, (kind, *_) in enumerate(rows):
            if kind in DIFF_COLOURS:
                sel = QTextEdit.ExtraSelection()
                sel.format.setBackground(DIFF_COLOURS[kind])
                sel.format.setProperty(QTextFormat.FullWidthSelection, True)
                if kind == "hunk":
                    sel.format.setForeground(QColor(C["azure"]))
                sel.cursor = QTextCursor(doc.findBlockByNumber(number))
                selections.append(sel)
        self.setExtraSelections(selections)


class Worker(QThread):
    line = Signal(str)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, job):
        super().__init__()
        self.job = job

    def run(self):
        try:
            self.done.emit(self.job(self.line.emit))
        except (ApiError, RepoError, auth.AuthError, update.UpdateError) as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # the window must survive anything a job raises
            self.failed.emit(f"{type(exc).__name__}: {exc}")


# ----- the pages -------------------------------------------------------------------------------

class GlowPage(QWidget):
    """A page lit like the website: a base colour under soft elliptical glows (CSS radial-gradient)."""
    BASE = C["surface"]

    def __init__(self):
        super().__init__()
        self.setObjectName("Page")

    def glows(self):
        """[(centre x, centre y, radius x, radius y, [(stop, colour), ...])] in pixels."""
        return []

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(self.BASE))
        for cx, cy, rx, ry, stops in self.glows():
            gradient = QRadialGradient(0, 0, 1)
            for at, colour in stops:
                gradient.setColorAt(at, colour)
            painter.save()
            painter.translate(cx, cy)
            painter.scale(rx, ry)               # a unit circle stretched into the ellipse
            painter.fillRect(QRectF(-cx / rx, -cy / ry, self.width() / rx, self.height() / ry), gradient)
            painter.restore()


class SignInPage(GlowPage):
    BASE = "#06080d"

    def glows(self):                        # --ok-hero-bg: ellipse 1400px 700px at 20% 0%
        return [(self.width() * 0.2, 0, 1400, 700,
                 [(0, QColor("#131a2a")), (0.5, QColor("#0a0d14")), (1, QColor("#06080d"))])]

    def __init__(self, win):
        super().__init__()
        logo = QLabel()
        logo.setPixmap(QPixmap(str(theme.ASSETS / "logo.png")).scaled(56, 56, Qt.KeepAspectRatio,
                                                                       Qt.SmoothTransformation))
        title = label("Welcome to datasheets.md", "h1", wrap=True)
        lead = label("Keep a folder on your computer in step with a datasheets.md workspace: datasheets, "
                     "original PDFs, parameters and a ready-to-use CAD library.", "lead", wrap=True)
        self.sign_in = button("Sign in to datasheets.md  ", "primary", win.do_sign_in, "open-in-new", "#ffffff")
        self.sign_in.setLayoutDirection(Qt.RightToLeft)
        create = button("Create an account", slot=win.do_create_account)
        note = label("Sign-in opens in your browser, so the app never sees your password.", "muted", wrap=True)
        self.server = label("", "mono")
        self.server.setStyleSheet(f"color: {C['variant']}; font-weight: 400;")
        rule = frame(rule="top")
        server_row = box("h", glyph_label("server-outline", C["secondary"], 18), label("Server", "muted"),
                         self.server, button("Change", "link", win.do_change_server), None, spacing=10)
        rule.setLayout(box("v", server_row, margins=(0, 14, 0, 0)))
        left = QWidget()
        left.setFixedWidth(460)
        box("v", None, logo, 12, eyebrow("Desktop app"), title, lead, 12,
            box("h", self.sign_in, create, None, spacing=12), note, 16, rule, None, spacing=14, parent=left)
        cards = []
        for name, head, text in (("file-document-outline", "Datasheets as text",
                                  "A digitised datasheet.md beside every original PDF."),
                                 ("chip", "A CAD library that stays current",
                                  "Symbols, footprints and 3D models for KiCad, Altium or Cadence."),
                                 ("swap-vertical", "Pull and push, like git",
                                  "Edit locally, then push your fixes back to the workspace.")):
            card = frame(card="true")
            box("h", glyph_label(name, size=22), box("v", label(head, "title"), label(text, "muted", wrap=True),
                                                    spacing=3), spacing=14, margins=(18, 14, 18, 14), parent=card)
            cards.append(card)
        box("h", left, 56, box("v", None, *cards, None, spacing=10), spacing=0, margins=(80, 0, 80, 0), parent=self)

    def set_server(self, server):
        self.server.setText(server.split("://", 1)[-1])

    def set_waiting(self, waiting):
        self.sign_in.setText("Waiting for your browser..." if waiting else "Sign in to datasheets.md  ")
        self.sign_in.setEnabled(not waiting)


def cad_choices(cad, tool):
    """[(text, value)] of the CAD library setting `cad`; "Workspace setting" names what the workspace's `tool` builds."""
    named = sync.CAD_TOOL_NAMES.get(tool, tool)
    if not tool:
        workspace = "Workspace setting"
    elif tool in library.CAD_FORMATS:
        workspace = f"Workspace setting ({named})"
    else:
        workspace = f"Workspace setting ({named}: not built yet, KiCad)"
    items = [(workspace, "workspace"), ("KiCad", "kicad"), ("Altium", "altium"), ("Cadence (beta)", "concept_hdl"),
             ("None", "none")]
    if not isinstance(cad, str):     # a list in dsmd.toml: shown, kept until another choice
        items.append((" + ".join(sync.CAD_TOOL_NAMES.get(c, c) for c in cad) + " (dsmd.toml)", cad))
    return items


def pick_cad(parent, items, cad, note, at):
    """The menu of the CAD library choices at `at`; the value picked, None for the same one or none."""
    menu = QMenu(parent)
    group = QActionGroup(menu)
    for text, value in items:
        action = menu.addAction(text)
        action.setCheckable(True)
        action.setChecked(value == cad)
        action.setData(value)
        group.addAction(action)
    menu.addSeparator()
    menu.addAction(note).setEnabled(False)
    chosen = menu.exec(at)
    return chosen.data() if chosen and chosen.data() is not None and chosen.data() != cad else None


class StartPage(GlowPage):
    """Let's get started: the workspaces on the server, and how to get one onto this computer."""

    def glows(self):                        # --ok-glow-azure in a 720 x 520 box off the top-right corner
        return [(self.width() - 240, -40, 509, 735, [(0, QColor(173, 198, 255, 46)), (0.7, QColor(173, 198, 255, 0))])]

    def __init__(self, win):
        super().__init__()
        self.setObjectName("Page")
        self.win = win
        self.avatar = avatar("?")
        self.who = label("", "muted")
        self.back = button("Back to the working copy", slot=win.show_work)
        chip = frame(card="true")
        chip.setStyleSheet("QFrame { border-radius: 16px; }")
        box("h", self.avatar, self.who, spacing=8, margins=(4, 4, 12, 4), parent=chip)
        header = box("h", box("v", label("Let's get started", "h1"),
                              label("Clone a datasheets.md workspace to a folder on this computer, "
                                    "or open one you already have.", "lead", wrap=True), spacing=10),
                     None, box("v", chip, self.back, None, spacing=10), spacing=24)
        self.filter = QLineEdit(placeholderText="Filter your workspaces")
        self.filter.setProperty("pill", True)
        self.filter.addAction(icon("magnify", C["secondary"], 18), QLineEdit.LeadingPosition)
        self.filter.textChanged.connect(self.apply_filter)
        refresh = button("", "icon", win.refresh_account, "refresh", C["variant"], 14)
        refresh.setToolTip("Refresh the list")
        self.list = list_widget()
        self.list.setStyleSheet("QListWidget { padding: 0; }")
        self.list.currentItemChanged.connect(lambda *_: self.update_actions())
        self.list.itemDoubleClicked.connect(lambda *_: self.primary.click())
        self.empty = label("", "muted", wrap=True)
        left = box("v", box("h", self.filter, refresh, spacing=10), 8, eyebrow("Your workspaces"), self.list,
                   self.empty, spacing=8)
        self.cad = None                         # the format chosen here for a clone; None: the workspace setting
        self.cad_button = button("", "action", self.choose_cad, "chip", C["azure"], 20)
        tail = glyph_label("chevron-down", C["secondary"], 16)
        passive(tail)
        box("h", None, tail, margins=(0, 0, 16, 0), parent=self.cad_button)
        self.primary = button("", "action", self.do_primary, "download-outline", "#ffffff", 20)
        self.primary.setProperty("primary", True)
        create = button("Create a new workspace on datasheets.md...", "action", win.do_create_workspace,
                        "plus", C["azure"], 20)
        local = button("Open a working copy already on this computer...", "action", win.do_open_folder,
                       "folder-open-outline", C["azure"], 20)
        tip = frame(card="tip")
        tip_text = label("<b>Tip</b>&nbsp; Drop a working copy folder onto this window to open it.", "lead",
                         wrap=True)
        box("h", glyph_label("lightbulb-on-outline", C["amber"]), tip_text, spacing=12, margins=(16, 12, 16, 12),
            parent=tip)
        right = QWidget()
        right.setFixedWidth(420)
        box("v", eyebrow("CAD library format"), self.cad_button, self.primary, 12, create, local, None, tip, spacing=12, parent=right)
        outer = box("v", header, 24, spacing=0, margins=(56, 40, 56, 32), parent=self)
        outer.addLayout(box("h", left, 40, right, spacing=0), 1)

    def show_workspaces(self, workspaces, local):
        """`local`: {workspace id: working copy folder} for the server's workspaces already on this computer."""
        current = self.selected()
        self.list.clear()
        for w in workspaces:
            on_disk = local.get(w["id"])
            meta = "On this computer" if on_disk else (w.get("user_role") or "").capitalize()
            if w.get("is_default"):
                meta += " · default"
            row = Row(w.get("name") or str(w["id"]), "", glyph_label("database-outline" if on_disk else
                                                                    "cloud-outline", C["secondary"], 16),
                      label(meta, "muted"), title_role="title", margins=(10, 6, 10, 6))
            item = add_row(self.list, row, {**w, "local": on_disk})
            if current and current["id"] == w["id"]:
                self.list.setCurrentItem(item)
        if self.list.currentItem() is None and self.list.count():
            self.list.setCurrentRow(0)
        self.empty.setText("" if workspaces else "No workspaces yet. Create one on datasheets.md, then refresh.")
        self.apply_filter()
        self.update_actions()

    def selected(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def apply_filter(self):
        text = self.filter.text().strip().lower()
        for i in range(self.list.count()):
            item = self.list.item(i)
            item.setHidden(bool(text) and text not in (item.data(Qt.UserRole).get("name") or "").lower())

    def update_actions(self):
        w = self.selected()
        items, cad = self.cad_setting()
        self.cad_button.setText(next(text for text, value in items if value == cad))
        self.cad_button.setEnabled(w is not None)
        self.primary.setEnabled(w is not None)
        if not w:
            self.primary.setText("Clone a workspace to this computer...")
        elif w["local"]:
            self.primary.setText(f"Open {w.get('name')}")
        else:
            self.primary.setText(f"Clone {w.get('name')} to this computer...")
        self.back.setVisible(self.win.repo is not None)

    def cad_setting(self):
        """(choices, value) for the selected workspace: its working copy's own setting when it has one here."""
        w = self.selected() or {}
        cad = Repo.find(w["local"]).config()["cad"] if w.get("local") else self.cad or "workspace"
        return cad_choices(cad, w.get("cad_tool")), cad

    def choose_cad(self):
        w, (items, cad) = self.selected(), self.cad_setting()
        note = "The next pull builds library/ for the choice." if w["local"] else "The clone builds library/ for the choice."
        chosen = pick_cad(self, items, cad, note, self.cad_button.mapToGlobal(QPoint(0, self.cad_button.height() + 4)))
        if chosen is not None:
            self.set_cad(chosen)

    def set_cad(self, cad):
        w = self.selected()
        if w["local"]:
            Repo.find(w["local"]).set_config(cad=cad)
        else:
            self.cad = cad
        self.update_actions()

    def do_primary(self):
        w = self.selected()
        if w and w["local"]:
            self.win.open_folder(w["local"])
        elif w:
            self.win.do_clone(w, self.cad)


class WorkPage(QWidget):
    """The working copy: toolbar, Changes and History on the left, the selected change or entry on the right."""

    def __init__(self, win):
        super().__init__()
        self.setObjectName("Page")
        self.win = win
        # toolbar
        self.workspace = Segment("database-outline", 250)
        self.cad = Segment("chip", 230)
        self.pull = Segment("arrow-down-circle-outline", 230, chevron=False)
        self.workspace.clicked.connect(win.show_switcher)
        self.cad.clicked.connect(win.show_cad_menu)
        self.pull.clicked.connect(win.do_pull)
        toolbar = frame("Toolbar")
        toolbar.setFixedHeight(50)
        box("h", self.workspace, self.cad, self.pull, None, spacing=0, parent=toolbar)
        self.notice = Banner()

        # sidebar: tabs
        self.tab_changes = button("", "tab")
        self.tab_history = button("History", "tab")
        self.tab_history.setObjectName("History")
        self.tab_label, self.count = label("Changes"), label("0", "count")
        self.tab_label.setStyleSheet("font-family: 'Space Grotesk'; font-size: 12px; font-weight: 600;")
        self.count.setFixedHeight(15)
        passive(self.tab_label, self.count)
        box("h", None, self.tab_label, self.count, None, spacing=6, margins=(0, 0, 0, 2),
            parent=self.tab_changes)            # the text sits above the 2 px underline, like History's
        tabs_group = QButtonGroup(self)
        for i, tab in enumerate((self.tab_changes, self.tab_history)):
            tab.setCheckable(True)
            tab.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)       # two equal halves
            tabs_group.addButton(tab, i)
        self.tab_changes.setChecked(True)
        tabs_group.idClicked.connect(self.show_tab)
        tabs = frame("Tabs")
        halves = box("h", spacing=0, parent=tabs)
        halves.addWidget(self.tab_changes, 1)
        halves.addWidget(self.tab_history, 1)

        # sidebar: changes
        self.filter = QLineEdit(placeholderText="Filter changed files")
        self.filter.setProperty("pill", True)
        self.filter.addAction(icon("magnify", C["secondary"], 18), QLineEdit.LeadingPosition)
        self.filter.textChanged.connect(self.apply_filter)
        self.summary_line = label("", "muted")
        heading = frame(rule="bottom")
        box("h", self.summary_line, margins=(12, 2, 12, 6), parent=heading)
        self.changes = list_widget()
        self.changes.currentItemChanged.connect(lambda *_: win.show_selected_change())
        self.avatar = button("?", "avatar", win.show_account_menu)
        self.message = QLineEdit(placeholderText="Summary (required)")
        self.message.textChanged.connect(lambda: win.update_push_button())
        self.description = QPlainTextEdit(placeholderText="Description (optional)")
        self.description.setProperty("role", "field")
        self.description.setFixedHeight(116)
        self.push = button("", "primary", win.do_push, "arrow-up-circle-outline", "#ffffff", 18)
        # The commit area of GitHub Desktop: flush with the sidebar, a rule above, no card around it.
        commit = frame("CommitBox")
        box("v", box("h", self.avatar, self.message, spacing=8), self.description, 4, self.push,
            spacing=6, margins=(8, 8, 8, 8), parent=commit)
        commit.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        changes_panel = QWidget()
        box("v", box("v", self.filter, margins=(8, 0, 8, 6)), heading, 4, self.changes, commit, spacing=0,
            parent=changes_panel)

        # sidebar: history
        self.history = list_widget()
        self.history.currentItemChanged.connect(lambda *_: win.show_selected_entry())
        self.history_note = label("", "muted", wrap=True)
        history_panel = QWidget()
        box("v", self.history, box("v", self.history_note, margins=(12, 6, 12, 10)), spacing=0, parent=history_panel)

        self.side = QStackedWidget()
        self.side.addWidget(changes_panel)
        self.side.addWidget(history_panel)
        sidebar = frame("Sidebar")
        sidebar.setFixedWidth(250)
        box("v", tabs, 8, self.side, spacing=0, parent=sidebar)

        # main: one changed file
        self.file_badge = badge("mod")
        self.file_path, self.file_stats = Elided("", "mono"), label("", "muted")
        self.pdf = button("Original PDF", slot=win.do_open_pdf, icon_name="file-pdf-box")
        self.edit = button("Open in editor", slot=win.do_open_in_editor, icon_name="pencil-outline")
        self.reveal = button(REVEAL, slot=win.do_reveal_file, icon_name="folder-outline")
        file_head = frame(rule="bottom")
        file_head.setFixedHeight(40)
        head = box("h", self.file_badge, spacing=8, margins=(12, 0, 12, 0), parent=file_head)
        head.addWidget(self.file_path, 1)
        for w in (self.file_stats, 8, self.pdf, self.edit, self.reveal):
            head.addSpacing(w) if isinstance(w, int) else head.addWidget(w)
        self.diff = DiffView()
        file_view = QWidget()
        box("v", file_head, self.diff, spacing=0, parent=file_view)

        # main: no local changes
        self.empty_text = label("", "lead", wrap=True)
        panel = frame(card="panel")
        panel_rows = []
        for title, key, text, slot, primary in (
                ("Pull the latest from datasheets.md", "Ctrl+Shift+P", "Pull", win.do_pull, True),
                ("Open the CAD library folder", "Ctrl+Shift+L", "Open library/", win.do_open_library, False),
                ("View the files of the working copy", "Ctrl+Shift+F", REVEAL, win.do_reveal_root, False),
                ("Open the workspace on datasheets.md", "Ctrl+Shift+G", "View on datasheets.md", win.do_open_web,
                 False)):
            keys = box("h", label("Workspace menu or", "muted"),
                       *[label(k, "kbd") for k in QKeySequence(key).toString(QKeySequence.NativeText).split("+")],
                       None, spacing=4)
            action = button(text, "primary" if primary else None, slot)
            row = frame(**({"rule": "top"} if panel_rows else {}))
            box("h", box("v", label(title, "title"), keys, spacing=6), None, action, spacing=20,
                margins=(20, 14, 20, 14), parent=row)
            panel_rows.append(row)
        box("v", *panel_rows, spacing=0, parent=panel)
        column = QWidget()
        column.setMaximumWidth(680)
        box("v", label("No local changes", "h2"), self.empty_text, 10, panel, spacing=12, parent=column)
        empty_view = QWidget()
        box("h", None, box("v", None, column, None), None, margins=(40, 40, 40, 40), parent=empty_view)

        # main: one history entry
        self.entry_title, self.entry_meta = label("", "h3", wrap=True), label("", "muted")
        self.entry_open = button("View part on datasheets.md", slot=win.do_open_entry_part, icon_name="open-in-new")
        self.entry_body = label("", "lead", wrap=True)
        self.entry_body.setAlignment(Qt.AlignTop)
        self.entry_body.setTextInteractionFlags(Qt.TextSelectableByMouse)
        entry_head = frame(rule="bottom")
        box("h", box("v", self.entry_title, self.entry_meta, spacing=8), None, self.entry_open, spacing=16,
            margins=(20, 16, 20, 14), parent=entry_head)
        entry_view = QWidget()
        box("v", entry_head, box("v", eyebrow("What changed"), self.entry_body, None, spacing=12,
                                 margins=(20, 16, 20, 16)), spacing=0, parent=entry_view)

        self.main = QStackedWidget()
        for view in (file_view, empty_view, entry_view):
            self.main.addWidget(view)
        self.file_view, self.empty_view, self.entry_view = file_view, empty_view, entry_view
        box("v", toolbar, self.notice, box("h", sidebar, self.main, spacing=0), spacing=0, parent=self)

    def show_tab(self, index):
        self.side.setCurrentIndex(index)
        self.tab_changes.setChecked(index == 0)
        self.tab_history.setChecked(index == 1)
        self.win.show_selected_change() if index == 0 else self.win.load_history()

    def apply_filter(self):
        text = self.filter.text().strip().lower()
        for i in range(self.changes.count()):
            item = self.changes.item(i)
            row = item.data(Qt.UserRole)
            item.setHidden(bool(text) and text not in row["path"].lower())


class Foldout(QWidget):
    """A panel over the window's content, the rest dimmed; a click beside it or Esc closes it. Part of the window
    and not a Qt.Popup: a popup that takes the keyboard focus can be closed again as it opens."""

    def __init__(self, win, panel, at, on_close):
        super().__init__(win.centralWidget())
        self.on_close = on_close
        self.setAttribute(Qt.WA_DeleteOnClose)
        panel.setParent(self)
        panel.adjustSize()
        panel.move(at)
        self.setGeometry(self.parentWidget().rect())
        self.parentWidget().installEventFilter(self)
        self.show()
        self.raise_()

    def closeEvent(self, event):
        self.on_close()
        event.accept()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Resize:
            self.setGeometry(watched.rect())
        return False

    def paintEvent(self, event):
        QPainter(self).fillRect(self.rect(), QColor(0, 0, 0, 110))

    def mousePressEvent(self, event):
        self.close()

    def keyPressEvent(self, event):
        self.close() if event.key() == Qt.Key_Escape else super().keyPressEvent(event)


class WorkspacePanel(QFrame):
    """The workspace switcher under the toolbar's first button: working copies here, then the server's."""

    def __init__(self, win, entries):
        super().__init__()
        self.setObjectName("Popup")
        self.setFixedWidth(340)
        self.win = win
        self.filter = QLineEdit(placeholderText="Filter workspaces")
        self.filter.setProperty("pill", True)
        self.filter.addAction(icon("magnify", C["secondary"], 18), QLineEdit.LeadingPosition)
        self.filter.textChanged.connect(self.apply_filter)
        self.list = list_widget()
        self.list.setStyleSheet("QListWidget { padding: 0; }")
        self.list.itemClicked.connect(self.pick)
        for heading, rows in entries:
            if not rows:
                continue
            add_row(self.list, box_widget(eyebrow(heading), margins=(10, 8, 10, 4)), None, selectable=False)
            for row in rows:
                mark = "check" if row.get("current") else row["icon"]
                widget = Row(row["name"], row["sub"], glyph_label(mark, C["azure"], 16), title_role="title")
                widget.sub.setProperty("role", "mono")
                widget.sub.setStyleSheet(f"font-size: 11px; font-weight: 400; color: {C['secondary']};")
                add_row(self.list, widget, row)
        self.list.setFixedHeight(min(380, sum(self.list.sizeHintForRow(i) + 2 for i in range(self.list.count())) + 4))
        footer = frame(rule="top")
        box("h", button("Clone workspace", slot=self.closing(win.show_start), icon_name="download-outline"),
            button("Open folder", slot=self.closing(win.do_open_folder), icon_name="folder-open-outline"),
            spacing=6, margins=(0, 10, 0, 0), parent=footer)
        box("v", self.filter, self.list, footer, spacing=6, margins=(10, 10, 10, 10), parent=self)

    def mousePressEvent(self, event):
        event.accept()                      # a click between the rows is not a click beside the panel

    def closing(self, slot):
        return lambda: (self.parentWidget().close(), slot())

    def pick(self, item):
        row = item.data(Qt.UserRole)
        if row:
            self.parentWidget().close()
            self.win.open_folder(row["folder"]) if row.get("folder") else self.win.do_clone(row["workspace"])

    def apply_filter(self):
        text = self.filter.text().strip().lower()
        for i in range(self.list.count()):
            row = self.list.item(i).data(Qt.UserRole)
            self.list.item(i).setHidden(bool(text) and (row is None or text not in row["name"].lower()))


def box_widget(*items, margins=(0, 0, 0, 0)):
    w = QWidget()
    w.setAttribute(Qt.WA_TranslucentBackground)
    box("h", *items, margins=margins, parent=w)
    return w


class Options(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Options")
        self.resize(760, 560)
        nav = list_widget("Nav")
        nav.setFixedWidth(180)
        for name, glyph_name in (("Account", "account-circle-outline"), ("Pull", "arrow-down-circle-outline"),
                                 ("Updates", "cog-outline")):
            QListWidgetItem(icon(glyph_name, C["variant"], 18), name, nav)
        nav_frame = frame("Sidebar")
        nav_frame.setFixedWidth(196)
        box("v", nav, margins=(8, 16, 8, 16), parent=nav_frame)
        pages = QStackedWidget()
        nav.currentRowChanged.connect(pages.setCurrentIndex)

        me = win.me or {}
        account = frame(card="true")
        account.setStyleSheet(f"QFrame {{ background: {C['high']}; }}")
        signed = _signed_in(win.server)
        box("h", avatar(model.initials(me) if me else "?", 32),
            box("v", label(model.display_name(me) if me else "Not signed in", "title"),
                label(me.get("email") or "", "muted"), spacing=4), None,
            button("Sign out", slot=lambda: (self.reject(), win.do_sign_out())) if signed else
            button("Sign in", slot=lambda: (self.reject(), win.do_sign_in())),
            spacing=14, margins=(16, 14, 16, 14), parent=account)
        self.server = QLineEdit(win.server)
        self.server.setFont(QFont(theme.MONO))
        pages.addWidget(self.section(eyebrow("Account"), account, 6, label("Server", "muted"), self.server,
                                     label("The datasheets.md server to sign in to. Changing it signs you in "
                                           "there.", "muted", wrap=True)))

        self.toggles = {}
        cfg = win.repo.config() if win.repo else {}
        pull_rows = [eyebrow("What to pull")]
        for key, title, text in (("markdown", "Markdown datasheets",
                                  "The digitised datasheet of every part, as datasheet.md."),
                                 ("pdf", "PDF datasheets", "The original manufacturer PDFs. The largest part of a pull."),
                                 ("sqlite", "SQLite database",
                                  "Parameters for every part, for your CAD tool's database library.")):
            check = QCheckBox(title)
            check.setChecked(cfg.get(key, True))
            check.setEnabled(win.repo is not None)
            self.toggles[key] = check
            hint = label(text, "muted", wrap=True)
            hint.setContentsMargins(26, 0, 0, 8)
            pull_rows += [check, hint]
        if not win.repo:
            pull_rows.append(label("Open a working copy to choose what it pulls.", "muted"))
        pages.addWidget(self.section(*pull_rows))

        self.check_result = label("", "muted", wrap=True)
        log_path = label(f"Activity log: {LOG}", "muted", wrap=True)
        log_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        pages.addWidget(self.section(eyebrow("Version"), label(f"{APP_NAME} {__version__}", "title"),
                                     box("h", button("Check for updates", slot=self.check), None), self.check_result,
                                     16, eyebrow("Activity"), box("h", button("Show activity log",
                                                                              slot=win.show_log), None), log_path))
        nav.setCurrentRow(0)
        save = button("Save", "primary", self.save)
        footer = frame(rule="top")
        box("h", None, button("Cancel", slot=self.reject), save, spacing=10, margins=(24, 14, 24, 14), parent=footer)
        box("v", box("h", nav_frame, pages, spacing=0), footer, spacing=0, parent=self)

    def section(self, *items):
        w = QWidget()
        box("v", *items, None, spacing=10, margins=(32, 24, 32, 24), parent=w)
        return w

    def check(self):
        self.check_result.setText("Checking...")

        def done(latest):
            self.check_result.setText(f"{latest} is available; the banner at the top updates the app." if latest
                                      else f"You have the latest version ({__version__}).")
            self.win.show_update(latest)
        self.win.run_background(lambda say: update.check_now(), done,
                                lambda message: self.check_result.setText(f"Could not check for updates: {message}"))

    def save(self):
        if self.win.repo:
            self.win.repo.set_config(**{key: box_.isChecked() for key, box_ in self.toggles.items()})
        server = self.server.text().strip().rstrip("/")
        self.accept()
        if server and server != self.win.server:
            self.win.set_server(server)


CAPTION_GLYPHS = {"min": "\ue921", "max": "\ue922", "restore": "\ue923", "close": "\ue8bb"}  # Segoe MDL2 Assets


class TitleBar(QFrame):
    """Windows: the logo, the menus and the window buttons in one strip, where the title bar was (winframe.py)."""
    GLYPHS = CAPTION_GLYPHS

    def __init__(self, win, menus):
        super().__init__()
        self.setObjectName("TitleBar")
        self.setFixedHeight(34)
        self.menus = menus
        logo = QLabel()
        logo.setPixmap(QPixmap(str(theme.ASSETS / "logo.png")).scaled(16, 16, Qt.KeepAspectRatio,
                                                                       Qt.SmoothTransformation))
        self.minimise = self.caption_button("min", win.showMinimized, "Minimise")
        self.maximise = self.caption_button("max", win.toggle_maximised, "Maximise")
        self.close_button = self.caption_button("close", win.close, "Close")
        self.close_button.setObjectName("Close")
        row = box("h", 12, logo, 6, menus, spacing=0, parent=self)
        row.setAlignment(menus, Qt.AlignVCenter)
        row.addStretch(1)
        for b in (self.minimise, self.maximise, self.close_button):
            row.addWidget(b)

    def caption_button(self, glyph_name, slot, tip):
        b = QPushButton(self.GLYPHS[glyph_name])
        b.setProperty("kind", "caption")
        b.setFixedSize(46, 34)
        b.setToolTip(tip)
        b.setFocusPolicy(Qt.NoFocus)
        b.clicked.connect(slot)
        return b

    def zone(self, point):
        """What is under a point of the bar: "max", "control" (a menu or another button) or "caption"."""
        child = self.childAt(point)
        if child is self.maximise:
            return "max"
        if child in (self.minimise, self.close_button):
            return "control"
        if child is self.menus and self.menus.actionAt(self.menus.mapFrom(self, point)) is not None:
            return "control"
        return "caption"

    def show_state(self, maximised):
        self.maximise.setText(self.GLYPHS["restore" if maximised else "max"])
        self.maximise.setToolTip("Restore" if maximised else "Maximise")

    def hover_max(self, hot):
        if self.maximise.property("hot") != hot:
            self.maximise.setProperty("hot", hot)
            self.maximise.style().unpolish(self.maximise)
            self.maximise.style().polish(self.maximise)


class LogDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Activity log")
        self.resize(820, 480)
        self.text = QPlainTextEdit()
        self.text.setObjectName("Log")
        self.text.setReadOnly(True)
        font = QFont(theme.MONO)
        font.setPixelSize(12)
        self.text.setFont(font)
        box("v", self.text, margins=(16, 16, 16, 16), parent=self)


# ----- the window ------------------------------------------------------------------------------

class Window(QMainWindow):
    title = None                            # the Windows title bar; Qt sends events before __init__ sets it
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(960, 600)
        self.setAcceptDrops(True)
        prefs = _prefs()
        self.place(prefs.get("geometry"))
        self.server = (prefs.get("server") or auth.default_server()).rstrip("/")
        self.me, self.workspaces, self.repo, self.rows, self.entries, self.waiting = None, [], None, [], [], []
        self.worker, self.background = None, []
        self.latest, self.updated_to = None, None
        self.started, self.last_line, self.job_name = 0.0, "", ""

        self.log = LogDialog(self)
        self.alert = Banner()
        self.signin, self.start, self.work = SignInPage(self), StartPage(self), WorkPage(self)
        self.pages = QStackedWidget()
        for p in (self.signin, self.start, self.work):
            self.pages.addWidget(p)
        central = QWidget()
        box("v", self.alert, self.pages, spacing=0, parent=central)
        self.setCentralWidget(central)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)            # no total known: a moving bar that says "alive"
        self.progress.setFixedWidth(140)
        self.busy_label = label()
        self.statusBar().addWidget(self.progress)
        self.statusBar().addWidget(self.busy_label, 1)
        self.statusBar().hide()
        self.timer = QTimer(self, interval=1000, timeout=self.tick)
        QTimer(self, interval=60_000, timeout=self.show_pull_time).start()
        # An app left open is told too, not only at start (the check is cached for the hour)
        QTimer(self, interval=update.CHECK_EVERY * 1000, timeout=self.check_update).start()
        self.title = None
        bar = self.build_menus()
        if sys.platform == "win32":         # one strip for the logo, the menus and the window buttons
            from . import winframe
            self.winframe = winframe
            self.setWindowFlags(self.windowFlags() | Qt.FramelessWindowHint)
            self.title = TitleBar(self, bar)
            self.setMenuWidget(self.title)
        else:
            self.setMenuBar(bar)

        self.signin.set_server(self.server)
        folder = prefs.get("folder")
        if _signed_in(self.server):
            self.refresh_account()
            self.open_folder(folder) if self.on_server(folder) else self.show_start()
        else:
            self.pages.setCurrentWidget(self.signin)
        self.update_actions()
        self.check_update()

    # ----- menus -----------------------------------------------------------------------------------

    def build_menus(self):
        def act(menu, text, slot, keys=None, repo=False):
            action = QAction(text, self)
            action.triggered.connect(slot)
            if keys:
                action.setShortcut(QKeySequence(keys))
                self.addAction(action)      # the shortcut works wherever the menus live
            menu.addAction(action)
            if repo:
                self.repo_actions.append(action)
            return action

        self.repo_actions = []
        bar = QMenuBar()
        file = bar.addMenu("&File")
        act(file, "Options...", self.show_options, "Ctrl+,")
        self.sign_out_action = act(file, "Sign out", self.do_sign_out)
        file.addSeparator()
        act(file, "Quit", self.close, "Ctrl+Q")
        ws = bar.addMenu("&Workspace")
        act(ws, "Switch workspace...", self.show_switcher, "Ctrl+T")
        act(ws, "Clone a workspace...", self.show_start, "Ctrl+Shift+O")
        act(ws, "Open a working copy...", self.do_open_folder, "Ctrl+O")
        ws.addSeparator()
        act(ws, "Pull", self.do_pull, "Ctrl+Shift+P", repo=True)
        act(ws, REVEAL, self.do_reveal_root, "Ctrl+Shift+F", repo=True)
        act(ws, "View on datasheets.md", self.do_open_web, "Ctrl+Shift+G", repo=True)
        act(ws, "Open the CAD library folder", self.do_open_library, "Ctrl+Shift+L", repo=True)
        ws.addSeparator()
        act(ws, "Discard changes to the selected file...", self.do_restore, repo=True)
        help_ = bar.addMenu("&Help")
        act(help_, "Check for updates...", self.do_check_update)
        act(help_, "Activity log", self.show_log, "Ctrl+Shift+A")
        act(help_, "datasheets.md website", lambda: _open(model.web_origin(self.server)))
        act(help_, f"About {APP_NAME}", lambda: QMessageBox.about(
            self, APP_NAME, f"<b>{APP_NAME}</b> {__version__}<br>The desktop app of dsmd: a working copy of "
                            "your datasheets.md workspace.<br><br>The same engine as the <code>dsmd</code> command."))
        return bar

    # ----- jobs ------------------------------------------------------------------------------------

    def client(self, workspace_id=None, server=None):
        server = server or self.server
        return Client(server, auth.Credentials(server), workspace_id)

    def repo_client(self):
        return self.client(self.repo.state["workspace_id"], self.repo.state["server"])

    def say(self, text):
        self.log.text.appendPlainText(text)
        self.last_line = text.strip().splitlines()[-1] if text.strip() else self.last_line
        if self.timer.isActive():
            self.tick()

    def tick(self):
        """Elapsed time + the latest log line, so a long job visibly moves."""
        seconds = int(time.monotonic() - self.started)
        self.busy_label.setText(f"{self.job_name}  {seconds // 60}:{seconds % 60:02d}  {self.last_line}")

    def run(self, name, job, on_done):
        """One job that changes things at a time (sign-in, clone, pull, push); the buttons wait for it."""
        if self.worker and self.worker.isRunning():
            self.alert.show_message(f"Wait for {self.job_name.lower()} to finish.")
            return
        self.job_name = name
        self.say(f"--- {name} ({time.strftime('%H:%M:%S')})")
        self.worker = Worker(job)
        self.worker.line.connect(self.say)
        self.worker.done.connect(on_done)
        self.worker.failed.connect(self.job_failed)
        self.worker.finished.connect(lambda: self.set_busy(False))
        self.alert.hide()
        self.set_busy(True)
        self.worker.start()

    def job_failed(self, message):
        self.say(f"Error: {message}")
        self.alert.show_message(f"{self.job_name} failed: {message}", "error", "Activity log", self.show_log)
        self.signin.set_waiting(False)
        if self.repo:
            self.refresh()

    def run_background(self, job, on_done, on_fail=None):
        """A read-only lookup (account, history, update check) beside the job."""
        worker = Worker(job)
        worker.done.connect(on_done)
        worker.failed.connect(on_fail or (lambda message: self.say(f"Error: {message}")))
        worker.finished.connect(lambda: self.background.remove(worker))
        self.background.append(worker)
        worker.start()

    def busy(self):
        return bool(self.worker and self.worker.isRunning())

    def set_busy(self, busy):
        self.statusBar().setVisible(busy)
        if busy:
            self.started, self.last_line = time.monotonic(), "Working..."
            self.tick()
            self.timer.start()
            QApplication.setOverrideCursor(Qt.BusyCursor)
        else:
            self.timer.stop()
            QApplication.restoreOverrideCursor()
        self.update_actions()

    def update_actions(self):
        busy = self.busy()
        for action in self.repo_actions:
            action.setEnabled(self.repo is not None and not busy)
        self.sign_out_action.setEnabled(_signed_in(self.server) and not busy)
        self.work.pull.setEnabled(not busy)
        self.work.cad.setEnabled(not busy)
        self.update_push_button()

    def place(self, saved):
        """Where the window was left; the first time, 1100 x 720 centred on the screen, smaller on a small one.
        Sizes are Qt's logical pixels, so Windows display scaling (125 %, 150 %) is already counted."""
        if saved and self.restoreGeometry(QByteArray.fromBase64(saved.encode())):
            screen = QGuiApplication.screenAt(self.frameGeometry().center())
            if screen and screen.availableGeometry().intersects(self.frameGeometry()):
                return                      # still on a screen that is plugged in
        area = (QGuiApplication.primaryScreen() or self.screen()).availableGeometry()
        width, height = min(1100, int(area.width() * 0.9)), min(720, int(area.height() * 0.9))
        self.resize(max(width, self.minimumWidth()), max(height, self.minimumHeight()))
        frame = self.frameGeometry()
        frame.moveCenter(area.center())
        self.move(frame.topLeft())

    def closeEvent(self, event):
        _save_prefs(geometry=bytes(self.saveGeometry().toBase64()).decode())
        if self.busy():
            answer = QMessageBox.question(self, APP_NAME, f"{self.job_name} is still running. Quit anyway? "
                                                          "It stops where it is; the next run picks up from there.")
            if answer != QMessageBox.Yes:
                event.ignore()
                return
            os._exit(0)                     # a worker thread cannot be stopped cleanly mid-request
        event.accept()

    def dragEnterEvent(self, event):
        if any(url.isLocalFile() and Path(url.toLocalFile()).is_dir() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            if url.isLocalFile() and Path(url.toLocalFile()).is_dir():
                self.open_folder(url.toLocalFile())
                return

    def showEvent(self, event):
        super().showEvent(event)
        if self.title and not getattr(self, "framed", False):
            self.framed = True
            try:
                self.winframe.install(int(self.winId()))
            except (AttributeError, OSError) as exc:    # an old Windows: still usable, only plainer
                self.say(f"Window frame: {exc}")

    # ----- the Windows title bar (winframe.py) -----------------------------------------------------

    def nativeEvent(self, kind, message):
        if self.title is not None and kind == b"windows_generic_MSG":
            return self.winframe.handle(self, message)
        return super().nativeEvent(kind, message)

    def zone(self):
        """The cursor in window coordinates, and what the title bar has there (None below it)."""
        point = self.mapFromGlobal(QCursor.pos())
        inside = 0 <= point.y() < self.title.height()
        return point.x(), point.y(), self.title.zone(self.title.mapFrom(self, point)) if inside else None

    def toggle_maximised(self):
        self.showNormal() if self.isMaximized() else self.showMaximized()

    def hover_max(self, hot):
        self.title.hover_max(hot)

    def changeEvent(self, event):
        super().changeEvent(event)
        if self.title is not None and event.type() == QEvent.WindowStateChange:
            self.title.show_state(self.isMaximized())

    # ----- updates ---------------------------------------------------------------------------------

    def check_update(self):
        """Once an hour at most (cached with the CLI's check); in the background, so it never holds up a button."""
        self.run_background(lambda say: update.available(), self.show_update, lambda message: None)

    def do_check_update(self):
        """Help > Check for updates: the index now, past the hourly cache; offline is said, not read as up to date."""
        def done(latest):
            self.show_update(latest)
            if not latest:
                QMessageBox.information(self, APP_NAME, f"You have the latest version ({__version__}).")
        self.run_background(lambda say: update.check_now(), done,
                            lambda message: QMessageBox.warning(self, APP_NAME, f"Could not check for updates: {message}"))

    def show_update(self, latest):
        self.latest = latest
        if not latest or latest == self.updated_to:     # installed; this process is the old version still
            return
        if FROZEN:      # a standalone app: pip cannot replace it
            self.alert.show_message(f"{APP_NAME} {latest} is available (you have {__version__}). "
                                    "Install it the way you installed this app.")
        else:
            self.alert.show_message(f"{APP_NAME} {latest} is available (you have {__version__}).", "notice",
                                    "Update now", self.do_update)

    def do_update(self):
        latest = self.latest

        def done(result):
            self.updated_to = latest
            if result.get("deferred"):      # Windows: the console updates once this app is gone, then starts it
                self.say(f"The update to {latest} runs in a new window; {APP_NAME} starts again when it is done.")
            else:
                self.say(f"Updated to {latest}; restarting")
                subprocess.Popen(_relaunch(), start_new_session=True, stdin=subprocess.DEVNULL)
            QTimer.singleShot(0, QApplication.quit)
        self.run("Update", lambda say: update.update_to(latest, say, restart=_relaunch()), done)

    # ----- account ---------------------------------------------------------------------------------

    def refresh_account(self):
        server = self.server

        def job(say):
            client = self.client(server=server)
            return client.get("/users/me/", workspace=False), client.get("/workspaces/", workspace=False)

        def done(result):
            self.me, self.workspaces = result
            initials = model.initials(self.me)
            self.work.avatar.setText(initials)
            self.work.avatar.setToolTip(f"{model.display_name(self.me)} · {server.split('://', 1)[-1]}")
            self.start.avatar.setText(initials)
            self.start.who.setText(f"Signed in to {server.split('://', 1)[-1]}")
            self.start.show_workspaces(self.workspaces, self.local_workspaces())

        def failed(message):
            self.say(f"Error: {message}")
            if not _signed_in(self.server):
                self.pages.setCurrentWidget(self.signin)
            else:
                self.alert.show_message(f"Cannot reach {server}: {message}", "error", "Retry", self.refresh_account)
        self.run_background(job, done, failed)

    def do_sign_in(self):
        server = self.server
        self.signin.set_waiting(True)

        def done(_):
            self.signin.set_waiting(False)
            _save_prefs(server=server)
            self.refresh_account()
            folder = _prefs().get("folder")
            self.open_folder(folder) if self.on_server(folder) else self.show_start()
        self.run("Sign-in", lambda say: auth.login(server, say=say), done)

    def do_sign_out(self):
        auth.logout(self.server)
        self.me, self.workspaces = None, []
        self.pages.setCurrentWidget(self.signin)
        self.update_actions()

    def do_change_server(self):
        server, ok = QInputDialog.getText(self, "Server", "The datasheets.md server to sign in to:",
                                          text=self.server)
        if ok and server.strip():
            self.set_server(server.strip().rstrip("/"))

    def set_server(self, server):
        self.server = server
        _save_prefs(server=server)
        self.signin.set_server(server)
        self.me, self.workspaces = None, []
        if _signed_in(server):
            self.refresh_account()
            if not self.repo or self.repo.state["server"] != server:
                self.show_start()
        else:
            self.pages.setCurrentWidget(self.signin)
        self.update_actions()

    def do_create_account(self):
        _open(model.web_origin(self.server) + "/auth/sign-up")

    def do_create_workspace(self):
        _open(model.web_origin(self.server) + "/workspace/settings")

    def show_account_menu(self):
        menu = QMenu(self)
        who = menu.addAction(f"{model.display_name(self.me or {})}  ·  {self.server.split('://', 1)[-1]}")
        who.setEnabled(False)
        menu.addSeparator()
        menu.addAction("Options...", self.show_options)
        menu.addAction("Sign out", self.do_sign_out)
        menu.exec(self.work.avatar.mapToGlobal(QPoint(0, -menu.sizeHint().height() - 4)))

    def show_options(self):
        Options(self).exec()

    def show_log(self):
        self.log.show()
        self.log.raise_()

    # ----- working copies --------------------------------------------------------------------------

    def recent(self):
        return [r for r in _prefs().get("recent", []) if (Path(r["folder"]) / ".dsmd").is_dir()]

    def on_server(self, folder):
        """Whether `folder` is a working copy of the server signed in to: another server's is not reopened."""
        return any(r["folder"] == folder and r.get("server") == self.server for r in self.recent())

    def local_workspaces(self):
        return {r["workspace_id"]: r["folder"] for r in self.recent() if r.get("server") == self.server}

    def show_start(self):
        if not _signed_in(self.server):
            self.pages.setCurrentWidget(self.signin)
            return
        self.start.show_workspaces(self.workspaces, self.local_workspaces())
        self.pages.setCurrentWidget(self.start)
        if not self.workspaces:
            self.refresh_account()

    def show_work(self):
        if self.repo:
            self.pages.setCurrentWidget(self.work)

    def do_open_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Open a working copy", str(Path.home()))
        if folder:
            self.open_folder(folder)

    def open_folder(self, folder):
        try:
            self.repo = Repo.find(folder)
        except RepoError as exc:
            QMessageBox.information(self, APP_NAME, f"{folder} is not a datasheets.md working copy.\n\n{exc}")
            return
        root, state = str(self.repo.root), self.repo.state
        entry = {"folder": root, "name": state.get("workspace_name") or str(state["workspace_id"]),
                 "workspace_id": state["workspace_id"], "server": state["server"]}
        _save_prefs(folder=root, recent=[entry] + [r for r in _prefs().get("recent", []) if r["folder"] != root][:RECENT - 1])
        self.say(f"Working copy {root} ({entry['name']})")
        self.work.workspace.show_text("Workspace", entry["name"])
        self.work.workspace.setToolTip(root)
        self.show_cad()
        self.show_pull_time()
        self.entries = []
        self.work.history.clear()
        self.work.show_tab(0)
        self.pages.setCurrentWidget(self.work)
        self.refresh()
        if not _signed_in(entry["server"]):
            self.alert.show_message(f"This working copy belongs to {_host(entry['server'])}; you are not signed in there.",
                                    "notice", "Sign in there", lambda: self.set_server(entry["server"]))

    def do_clone(self, workspace, cad=None):
        name = workspace.get("name") or str(workspace["id"])
        parent = QFileDialog.getExistingDirectory(self, f"Where should {name} go?",
                                                  _prefs().get("parent") or str(Path.home() / "Documents"))
        if not parent:
            return
        target = Path(parent) / model.slug(name)
        if target.exists() and any(target.iterdir()) and \
                not Repo.unfinished(target, self.server, workspace["id"]):
            state = Repo.find(target).state if (target / ".dsmd").is_dir() else {}
            if (state.get("server"), state.get("workspace_id")) == (self.server, workspace["id"]):
                self.open_folder(target)
            else:
                QMessageBox.information(self, APP_NAME, f"{target} already exists and is not empty. "
                                                        "Choose another place.")
            return
        _save_prefs(parent=parent)
        client = self.client()

        def done(result):
            self.say(f"Cloned {result['parts']} parts")
            if result["library_error"]:
                self.say(f"warning {result['library_error']}")
            self.note_pull(target)
            self.open_folder(target)
        self.run(f"Clone of {name}", lambda say: sync.clone(client, workspace["id"], str(target), say=say, cad=cad),
                 done)

    def show_switcher(self):
        shown = self.findChild(Foldout)
        if shown:                           # Ctrl+T again
            shown.close()
            return
        if not self.repo and not self.recent():
            self.show_start()
            return
        current = str(self.repo.root) if self.repo else None
        local = [{"name": r["name"], "folder": r["folder"], "icon": "database-outline",
                  "sub": r["folder"] if r.get("server") == self.server else f"{_host(r.get('server') or '?')} · {r['folder']}",
                  "current": r["folder"] == current} for r in self.recent()]
        here = self.local_workspaces()
        remote = [{"name": w.get("name") or str(w["id"]), "sub": "Not on this computer", "workspace": w,
                   "icon": "cloud-outline"} for w in self.workspaces if w["id"] not in here]
        panel = WorkspacePanel(self, [("On this computer", local), (f"On {_host(self.server)}", remote)])
        button = self.work.workspace
        at = button.mapTo(self.centralWidget(), QPoint(8, button.height() + 6)) \
            if self.pages.currentWidget() is self.work else QPoint(8, 46)
        Foldout(self, panel, at, lambda: button.set_open(False))
        button.set_open(True)
        panel.filter.setFocus()

    # ----- CAD library choice ----------------------------------------------------------------------

    def cad_items(self):
        cad, tool = self.repo.config()["cad"], self.repo.state.get("workspace_cad_tool")
        return cad_choices(cad, tool), cad, sync.CAD_TOOL_NAMES.get(tool, tool)

    def show_cad(self):
        items, cad, named = self.cad_items()
        if cad == "workspace":
            value, note = (named or "KiCad"), "workspace setting"
        else:
            value, note = next(text for text, v in items if v == cad), "this working copy"
        self.work.cad.show_text("CAD library", f"{value} <span style='font-family: Inter; font-size: 11px; "
                                               f"font-weight: 400; color: {C['secondary']};'>· {note}</span>")

    def show_cad_menu(self):
        if not self.repo:
            return
        items, cad, _ = self.cad_items()
        self.work.cad.set_open(True)
        chosen = pick_cad(self, items, cad, "The next pull builds library/ for the choice.",
                          self.work.cad.mapToGlobal(QPoint(8, self.work.cad.height() + 6)))
        self.work.cad.set_open(False)
        if chosen is not None:
            self.repo.set_config(cad=chosen)
            self.show_cad()

    # ----- status ----------------------------------------------------------------------------------

    def note_pull(self, root):
        pulled = _prefs().get("pulled", {})
        pulled[str(Path(root).resolve())] = time.time()
        _save_prefs(pulled=pulled)

    def show_pull_time(self):
        if not self.repo:
            return
        when = _prefs().get("pulled", {}).get(str(self.repo.root))
        self.work.pull.show_text("", "Pull", f"Last pulled {model.ago(when)}" if when else
                                 "Fetch and merge the server's changes")

    def refresh(self):
        """Re-read the working copy: the change list, the push box and the notices."""
        if not self.repo:
            return
        try:
            report = sync.status(self.repo)
        except (RepoError, OSError, ValueError) as exc:
            self.work.notice.show_message(f"Cannot read the working copy: {exc}", "error")
            return
        w = self.work
        selected = w.changes.currentItem().data(Qt.UserRole)["path"] if w.changes.currentItem() else None
        self.rows = model.changes(report)
        w.changes.blockSignals(True)
        w.changes.clear()
        for row in self.rows:
            line = Row(f"{row['part']}/{row['file']}", right=badge(row["badge"], row["tip"]), margins=(10, 6, 10, 6))
            line.title.mode = Qt.ElideMiddle        # one line per file, as GitHub Desktop: the file name stays visible
            line.setToolTip(row["path"])
            item = add_row(w.changes, line, row)
            if row["path"] == selected:
                w.changes.setCurrentItem(item)
        if w.changes.currentItem() is None and self.rows:
            w.changes.setCurrentRow(0)
        w.changes.blockSignals(False)
        w.apply_filter()
        parts = len({r["part"] for r in self.rows})
        w.summary_line.setText(f"{len(self.rows)} changed file{'s' * (len(self.rows) != 1)}"
                               + (f" in {parts} part{'s' * (parts != 1)}" if self.rows else ""))
        w.count.setText(str(len(self.rows)))
        w.count.setVisible(bool(self.rows))
        lines, self.waiting = model.notices(report), model.upstream(report)
        if lines:
            w.notice.show_message("  ".join(lines), "notice", *(("Details", self.show_upstream) if self.waiting else ()))
        else:
            w.notice.hide()
        w.empty_text.setText(f"Everything in {self.repo.root} matches what you last pulled. "
                             "A few things you can do next:")
        self.update_push_button()
        if w.side.currentIndex() == 0:
            self.show_selected_change()

    def show_upstream(self):
        """The parts whose public part changed rows that wait for a decision, one per line."""
        dialog = QDialog(self)
        dialog.setWindowTitle("Public changes waiting for your decision")
        dialog.resize(720, 480)
        text = QPlainTextEdit()
        text.setObjectName("Log")
        text.setReadOnly(True)
        text.setFont(QFont(theme.MONO))
        text.setPlainText("\n".join(f"{part:<32} {rows:>4} row{'s' * (rows != 1)}   dsmd upstream {part}"
                                     for part, rows in self.waiting))
        hint = label("Each part's public part changed rows you also have. Compare and decide with the command "
                     "shown, in a terminal in the working copy: take the public value or keep yours.", "muted",
                     wrap=True)
        box("v", hint, text, box("h", None, button("Close", slot=dialog.accept)), spacing=12,
            margins=(20, 20, 20, 20), parent=dialog)
        dialog.exec()

    def update_push_button(self):
        w = self.work
        pushable = sum(1 for r in self.rows if r["state"] in model.PUSHABLE)
        name = (self.repo.state.get("workspace_name") if self.repo else None) or "the workspace"
        w.push.setText(f"Push {pushable} change{'s' * (pushable != 1)} to {name}" if pushable else f"Push to {name}")
        ok = bool(self.repo) and model.can_push(self.rows) and not self.busy()
        w.push.setEnabled(ok and bool(w.message.text().strip()))
        w.message.setEnabled(ok)
        w.description.setEnabled(ok)
        if not model.can_push(self.rows) and self.rows:
            w.push.setToolTip("Resolve the conflicts and read-only edits first")
        else:
            w.push.setToolTip("" if w.message.text().strip() or not ok else "Write a summary first")

    def selected_change(self):
        item = self.work.changes.currentItem()
        return item.data(Qt.UserRole) if item else None

    def show_selected_change(self):
        w, row = self.work, self.selected_change()
        if not row:
            w.main.setCurrentWidget(w.empty_view)
            return
        try:
            text = sync.diff(self.repo, row["path"])
        except (RepoError, OSError, UnicodeDecodeError) as exc:
            text = ""
            self.say(f"Error: cannot diff {row['path']}: {exc}")
        rows = model.diff_rows(text)
        adds, dels = sum(r[0] == "add" for r in rows), sum(r[0] == "del" for r in rows)
        w.file_badge.setProperty("badge", row["badge"])
        w.file_badge.setText(glyph(BADGE_GLYPHS[row["badge"]]))
        w.file_badge.setToolTip(row["tip"])
        w.file_badge.style().unpolish(w.file_badge)
        w.file_badge.style().polish(w.file_badge)
        w.file_path.setText(row["path"])
        w.file_path.setToolTip(row["path"])
        w.file_stats.setText(f"+{adds} −{dels}")
        w.pdf.setVisible(bool(row.get("uuid")))
        w.edit.setEnabled(self.repo.working(row["path"]).exists())
        w.diff.show_rows(rows)
        w.main.setCurrentWidget(w.file_view)

    # ----- history ---------------------------------------------------------------------------------

    def load_history(self):
        if not self.repo:
            return
        w = self.work
        w.history_note.setText("Loading the pushes...")
        repo, client = self.repo, self.repo_client()

        def done(data):
            self.entries = data.get("entries") or []
            w.history.clear()
            for e in self.entries:
                title = (e.get("message") or "").strip().splitlines()[0] if e.get("message") else "(no summary)"
                meta = " · ".join(x for x in (e.get("user"), self.when(e.get("at")), e.get("part_number")) if x)
                circle = glyph_label("arrow-up", C["azure"], 14)
                circle.setFixedSize(24, 24)
                circle.setAlignment(Qt.AlignCenter)
                circle.setStyleSheet(circle.styleSheet() + f"background: {C['high']}; border-radius: 12px;")
                add_row(w.history, Row(title, meta, circle, title_role=None), e)
            w.history_note.setText("Pushes to this workspace, newest first." if self.entries else "No pushes yet.")
            if self.entries:
                w.history.setCurrentRow(0)
            self.show_selected_entry()
        self.run_background(lambda say: sync.log(repo, client), done,
                            lambda message: w.history_note.setText(f"Cannot load the history: {message}"))

    @staticmethod
    def when(at):
        if not at:
            return ""
        try:
            return model.ago(datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp())
        except ValueError:
            return at[:16].replace("T", " ")

    def show_selected_entry(self):
        w = self.work
        item = w.history.currentItem()
        if not item:
            w.entry_title.setText("No pushes yet")
            w.entry_meta.setText("")
            w.entry_body.setText("Every push to this workspace shows here, newest first, with what it changed.")
            w.entry_open.hide()
            w.main.setCurrentWidget(w.entry_view)
            return
        e = item.data(Qt.UserRole)
        message = (e.get("message") or "(no summary)").strip()
        w.entry_title.setText(message.splitlines()[0])
        w.entry_meta.setText(" · ".join(x for x in (e.get("user"), (e.get("at") or "")[:16].replace("T", " "),
                                                    e.get("part_number")) if x))
        counts = []
        for key, value in (e.get("summary") or {}).items():
            if isinstance(value, dict):
                ops = ", ".join(f"{op} {n}" for op, n in value.items() if n)
                counts.append(f"{key}: {ops}" if ops else key)
            else:
                counts.append(f"{key}: {value}")
        body = "\n".join(message.splitlines()[1:]).strip()
        w.entry_body.setText("\n".join(([body, ""] if body else []) + counts) or "No details recorded.")
        w.entry_open.setVisible(bool(e.get("part_uuid") and e["part_uuid"] in self.repo.parts()))
        w.main.setCurrentWidget(w.entry_view)

    def do_open_entry_part(self):
        item = self.work.history.currentItem()
        if item:
            self.open_part_page(item.data(Qt.UserRole)["part_uuid"])

    def open_part_page(self, ident):
        try:
            url = sync.web_url(self.repo, ident)
        except RepoError as exc:
            url = None
            self.say(f"Error: {exc}")
        if url:
            _open(url)
        else:
            self.alert.show_message("This part has no web page recorded yet; pull first.")

    # ----- actions on the working copy --------------------------------------------------------------

    def do_pull(self):
        if not self.repo:
            self.show_start()
            return
        repo, client = self.repo, self.repo_client()

        def job(say):
            with repo.lock():
                return sync.pull(repo, client, say=say)

        def done(report):
            if report.get("up_to_date"):
                self.say("Already up to date")
            else:
                self.say(f"Pulled {report['changed_files']} files; {len(report['conflicts'])} conflicts")
            for c in report["conflicts"]:
                self.say(f"CONFLICT {c['path']} ({c['conflicts']} rows)")
            for w in report["warnings"]:
                self.say(f"warning {w}")
            self.note_pull(repo.root)
            self.show_pull_time()
            self.show_cad()                 # the pull re-read the workspace's CAD tool
            self.refresh()
            if report["conflicts"]:
                self.alert.show_message(f"The pull left {len(report['conflicts'])} conflicts; resolve the "
                                        "<<<<<<< markers in the files marked red, then push.", "error")
            elif report["warnings"] or report.get("library_error"):
                self.alert.show_message("The pull finished with warnings.", "notice", "Activity log", self.show_log)
            elif report.get("up_to_date"):
                self.alert.show_message("You're up to date: nothing new on datasheets.md since your last pull.")
        self.run("Pull", job, done)

    def do_push(self):
        w = self.work
        summary, description = w.message.text().strip(), w.description.toPlainText().strip()
        if not summary:
            return
        message = summary + (f"\n\n{description}" if description else "")
        repo, client = self.repo, self.repo_client()

        def job(say):
            with repo.lock():
                return sync.push(repo, client, message, say=say)

        def done(result):
            for r in result["applied"]:
                self.say(f"applied  {r['path']}")
            for r in result["stale"]:
                self.say(f"stale    {r['path']}: pull first, then push again")
            rejected = []
            for r in result["rejected"]:
                for e in r["errors"] or [{"error": "rejected"}]:
                    rejected.append(f"{r['path']}/{e.get('file') or ''}:{e.get('line') or ''} {e['error']}")
                    self.say(f"rejected {rejected[-1]}")
            if result["stale"] or rejected:
                self.alert.show_message(f"{len(result['applied'])} pushed; {len(result['stale'])} changed on the "
                                        f"server (pull, then push again), {len(result['rejected'])} rejected.",
                                        "error", "Activity log", self.show_log)
            else:
                w.message.clear()
                w.description.clear()
            self.refresh()
            self.entries = []
        self.run("Push", job, done)

    def do_restore(self):
        row = self.selected_change()
        if not row:
            return
        if QMessageBox.question(self, APP_NAME, f"Discard your changes to {row['path']}? "
                                                "This puts back the copy you last pulled.") != QMessageBox.Yes:
            return
        try:
            with self.repo.lock():
                sync.restore(self.repo, row["path"])
        except RepoError as exc:
            self.alert.show_message(str(exc), "error")
        self.refresh()

    def do_open_pdf(self):
        row = self.selected_change()
        if not row or not row.get("uuid"):
            return
        repo, client = self.repo, self.repo_client()
        self.run_background(lambda say: sync.pdf(repo, client, row["uuid"]), _open,
                            lambda message: self.alert.show_message(f"No PDF: {message}", "error"))

    def do_open_in_editor(self):
        row = self.selected_change()
        if row:
            _open(self.repo.working(row["path"]))

    def do_reveal_file(self):
        row = self.selected_change()
        if row:
            path = self.repo.working(row["path"])
            _reveal(path if path.exists() else path.parent)

    def do_reveal_root(self):
        if self.repo:
            _open(self.repo.root)

    def do_open_library(self):
        if not self.repo:
            return
        folder = self.repo.working("library")
        if folder.is_dir():
            _open(folder)
        else:
            self.alert.show_message("library/ is not built yet; pull to build it.")

    def do_open_web(self):
        if not self.repo:
            return
        sample = next((sync.web_url(self.repo, uuid) for uuid in list(self.repo.parts())[:1]), None)
        _open(model.web_origin(self.repo.state["server"], sample) + "/library/priv")


# ----- start -----------------------------------------------------------------------------------

def _relaunch():
    """The command line that starts this app again, without a console window on Windows."""
    exe = Path(sys.executable)
    if sys.platform == "win32" and exe.with_name("pythonw.exe").exists():
        exe = exe.with_name("pythonw.exe")
    return [str(exe), "-m", "datasheets_md.gui", "--foreground"]


def _detach():
    """Relaunch in the background with output in LOG, so the terminal gets its prompt back."""
    path, log = open_log(LOG)
    flags = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
             if sys.platform == "win32" else {"start_new_session": True})
    subprocess.Popen([sys.executable, "-m", "datasheets_md.gui", "--foreground"],
                     stdin=subprocess.DEVNULL, stdout=log, stderr=log, **flags)
    if path:
        log.close()
    print(f"{APP_NAME} started; log: {path or 'none, no writable folder'}")
    return 0


def _desktop_entry():
    """Wayland ignores window icons: the taskbar takes the icon from the .desktop file named
    after the app id. Rewritten when stale, since the venv paths move on reinstall."""
    path = Path(platformdirs.user_data_dir("applications")) / f"{APP_ID}.desktop"
    text = (f"[Desktop Entry]\nType=Application\nName={APP_NAME}\nComment=datasheets.md workspace sync\n"
            f"Exec={sys.executable} -m datasheets_md.gui.app --foreground\nIcon={ICON}\n"
            "Terminal=false\nCategories=Development;Electronics;\n")
    try:
        if not path.exists() or path.read_text() != text:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    except OSError:
        pass                                # cosmetic: never block the window over an icon


def application():
    """The QApplication, themed: fonts, the dark palette and the stylesheet."""
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")                  # the same widgets on every OS, so the stylesheet looks the same
    theme.load_fonts()
    app.setPalette(theme.palette())
    app.setFont(QFont(theme.BODY, 10))
    app.setStyleSheet(theme.STYLE)
    if ICON.exists():
        app.setWindowIcon(QIcon(str(ICON)))   # every window + the macOS dock
    return app


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--foreground" not in argv and not FROZEN:
        return _detach()
    # Qt's Wayland text-input warns on every refocus (a window drag); harmless. QT_LOGGING_RULES still wins.
    QLoggingCategory.setFilterRules("qt.qpa.wayland.textinput=false")
    if sys.platform == "win32":             # taskbar button under our icon, not python.exe's
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    elif sys.platform.startswith("linux") and not FROZEN:
        _desktop_entry()
    QGuiApplication.setDesktopFileName(APP_ID)
    app = application()
    window = Window()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
