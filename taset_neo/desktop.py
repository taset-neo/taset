"""Native owner workbench for one local workspace (PySide6 Qt Widgets).

The window talks to the workspace store directly through the same operations
as the browser workbench (``web.action``). It never starts a server. Imports,
draft preparation and approvals run on a worker thread with their own Store
connection, so the window stays responsive while files are read and indexed.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path

from PySide6.QtCore import (
    QDateTime,
    QEvent,
    QLocale,
    QObject,
    QPoint,
    QRect,
    QPointF,
    QRectF,
    QRunnable,
    QSettings,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QDesktopServices,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QApplication,
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import workflows
from .inputs import MAX_BYTES, read_input
from .store import Store
from .web import action

HERE = Path(__file__).resolve().parent
SPRITE = HERE / "mira-sprite.png"
STYLESHEET = HERE / "desktop.qss"
REDUCE_MOTION = os.environ.get("TASET_REDUCE_MOTION") == "1"
DELETED_NOTICE = "previously deleted; explicit reimport required"

# ---------------------------------------------------------------- palette
# Every text colour must stay readable on every background it can sit on; tests/test_contrast.py checks it.

LIGHT = {
    "canvas": "#F5F0E6",
    "surface": "#FBF8F1",
    "sidebar": "#EDE6D7",
    "field": "#FFFDF8",
    "ink": "#1E1A15",
    "ink_soft": "#443E36",
    "muted": "#5E5549",
    "line": "#E3DACA",
    "line_strong": "#CFC4B0",
    "hover": "#EAE2D2",
    "selected": "#E1D7C3",
    "chip": "#ECE5D6",
    "accent": "#2F5A3F",
    "accent_hover": "#244A32",
    "accent_soft": "#E3EBE0",
    "accent_line": "#B7CBB8",
    "on_accent": "#FBF8F1",
    "warn": "#754A08",
    "warn_soft": "#F4E8CF",
    "warn_line": "#E2CC9C",
    "danger": "#9B3A2C",
    "danger_soft": "#F5E2DC",
    "danger_line": "#DDB3A9",
    "ink_button": "#1E1A15",
    "ink_button_hover": "#3A332A",
    "on_ink": "#F5F0E6",
}
DARK = {
    "canvas": "#1A1814",
    "surface": "#221F1A",
    "sidebar": "#15130F",
    "field": "#1E1B17",
    "ink": "#EFE7D8",
    "ink_soft": "#D6CDBD",
    "muted": "#ADA393",
    "line": "#2F2B24",
    "line_strong": "#433D33",
    "hover": "#2A261F",
    "selected": "#353027",
    "chip": "#2C2821",
    "accent": "#9AC2A3",
    "accent_hover": "#B0D2B7",
    "accent_soft": "#243029",
    "accent_line": "#3E5646",
    "on_accent": "#14130F",
    "warn": "#E0B66C",
    "warn_soft": "#33291A",
    "warn_line": "#5A4826",
    "danger": "#E08C7B",
    "danger_soft": "#3A221D",
    "danger_line": "#6A3A31",
    "ink_button": "#EFE7D8",
    "ink_button_hover": "#D8CEBD",
    "on_ink": "#1A1814",
}
THEME = dict(LIGHT)

STATES = {
    "ready": ("Awaiting your approval", "warn"),
    "approved": ("Approved · finishing", "accent"),
    "dispatching": ("Publishing", "accent"),
    "applied": ("Done", "accent"),
    "withdrawn": ("Withdrawn", "muted"),
    "canceled": ("Canceled", "muted"),
    "expired": ("Expired unapproved", "muted"),
    "stale": ("Sources changed · not written", "danger"),
    "conflict": ("Conflict · not written", "danger"),
    "uncertain": ("Outcome uncertain", "danger"),
}
EXPLAIN = {
    "approved": "Your approval is recorded and the action has not finished. Check again to finish it.",
    "dispatching": "The publication was sent and is waiting for confirmation. Check again to reconcile it.",
    "applied": "Done after your approval of this exact version.",
    "withdrawn": "The created file was moved into this workspace's withdrawal folder. Its contents are preserved.",
    "canceled": "You canceled this draft. Nothing was written.",
    "expired": "The probation window ended before approval, so nothing was written. Prepare it again for a fresh draft.",
    "stale": "A cited source changed or was deleted after this draft was prepared, so nothing was written.",
    "conflict": "Something already existed at the target, so nothing was overwritten.",
    "uncertain": "The remote outcome could not be confirmed. Check again to reconcile it by reading it back.",
}
OPS = {
    "create_file": ("Create a cited brief", "Approve and create file", "Will create"),
    "publish_webdav": ("Publish a cited brief", "Approve and publish externally", "Will publish to"),
    "withdraw_file": ("Withdraw a created file", "Approve withdrawal", "Will move"),
    "delete_webdav": ("Withdraw a remote publication", "Approve remote deletion", "Will delete"),
}
MESSAGES = {
    "imports paused": "Imports are paused. Resume them in Settings.",
    "workspace ingestion paused": "Imports are paused. Resume them in Settings.",
    "no eligible sources": "No source matches that search yet, so there is nothing to cite.",
    "preview changed": "This draft changed since you read it. Review the current version and approve again.",
    "preview changed or no longer editable": "This draft changed or can no longer be edited. Review the current version.",
    "citation unavailable": "That evidence is no longer available. Its source changed or was deleted.",
    "no readable evidence": "There is no readable text in that source.",
    "source revision changed": "This source changed in the meantime. Try again.",
    "source unavailable": "That source is no longer in memory.",
    DELETED_NOTICE: "You deleted this file earlier. Importing it again needs your confirmation.",
}


def explain(error) -> str:
    text = str(error).strip() or error.__class__.__name__
    if text in MESSAGES:
        return MESSAGES[text]
    if text.startswith("preview unavailable: "):
        state = text.split(": ", 1)[1]
        return f"This draft can no longer be approved ({STATES.get(state, (state,))[0].lower()})."
    if text.startswith("'") and text.endswith("'"):
        return f"Missing field {text}."
    return text[:1].upper() + text[1:]


# ---------------------------------------------------------------- type & helpers


def _base_points() -> float:
    size = QApplication.font().pointSizeF()
    return size if size > 0 else 12.0


_DISPLAY: list[str] = []


def display_family() -> str:
    if not _DISPLAY:
        families = set(QFontDatabase.families())
        preferred = ("Iowan Old Style", "Charter", "Georgia", "Cambria", "Palatino", "Book Antiqua")
        _DISPLAY.append(next((f for f in preferred if f in families), QApplication.font().family()))
    return _DISPLAY[0]


def font(scale=1.0, weight=None, family=None) -> QFont:
    f = QFont(QApplication.font())
    if family:
        f.setFamily(family)
    f.setPointSizeF(_base_points() * scale)
    if weight is not None:
        f.setWeight(weight)
    return f


def mono() -> QFont:
    f = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    f.setPointSizeF(_base_points() * 0.88)
    return f


def heading(text, level=1) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName(f"H{level}")
    if level == 1:
        lab.setFont(font(2.0, QFont.Weight.Medium, display_family()))
    elif level == 2:
        lab.setFont(font(1.42, QFont.Weight.Medium, display_family()))
    else:
        lab.setFont(font(1.06, QFont.Weight.DemiBold))
    lab.setWordWrap(True)
    lab.setAccessibleName(text)
    lab.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
    return lab


def text_label(text="", name="Body", scale=1.0, selectable=False, wrap=True) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName(name)
    lab.setWordWrap(wrap)
    lab.setFont(font(scale))
    lab.setTextFormat(Qt.TextFormat.PlainText)
    if selectable:
        lab.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
    return lab


def section(text) -> QLabel:
    """A section heading in sentence case: quieter than a page title, never shouted in capitals."""
    lab = QLabel(text)
    lab.setObjectName("Section")
    lab.setFont(font(0.92, QFont.Weight.DemiBold))
    lab.setAccessibleName(text)
    return lab


def restyle(widget, **props):
    for key, value in props.items():
        widget.setProperty(key, value)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def button(text, role=None, slot=None, accessible=None, tip=None) -> QPushButton:
    b = QPushButton(text)
    if role:
        b.setProperty("role", role)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setFocusPolicy(Qt.FocusPolicy.TabFocus)
    b.setAccessibleName(accessible or text.rstrip("…"))
    if tip:
        b.setToolTip(tip)
    if slot:
        b.clicked.connect(lambda _=False: slot())
    return b


def chip(text="", tone="muted") -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("Chip")
    lab.setFont(font(0.82, QFont.Weight.Medium))
    lab.setProperty("tone", tone)
    lab.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
    return lab


def set_chip(lab: QLabel, text: str, tone: str):
    lab.setText(text)
    lab.setAccessibleName(text)
    restyle(lab, tone=tone)


def card(name="Card") -> QFrame:
    frame = QFrame()
    frame.setObjectName(name)
    return frame


def divider() -> QFrame:
    line = QFrame()
    line.setObjectName("Divider")
    return line


def clear_layout(layout: QLayout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget() is not None:
            item.widget().deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


def when(ts) -> str:
    stamp = QDateTime.fromSecsSinceEpoch(int(ts))
    return QLocale().toString(stamp, QLocale.FormatType.ShortFormat)


def local_stamp(iso: str) -> str:
    """A source timestamp in the reader's own zone, e.g. ``Thu 26 Nov 2026, 01:30:00 IST``."""
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone().strftime("%a %d %b %Y, %H:%M:%S %Z")
    except ValueError:
        return str(iso)


def place(ev) -> str:
    """Where an excerpt came from, for people: a screen reading becomes 'Fri 27 Nov, 13:30 · Chrome ·
    Window title · site' in the reader's own time zone; other excerpts keep their locator."""
    if ev.get("channel") != "screen" or not ev.get("captured_at"):
        return str(ev.get("locator", ""))
    from .activity import app_label, site_of
    try:
        stamp = datetime.fromisoformat(str(ev["captured_at"]).replace("Z", "+00:00")).astimezone().strftime("%a %d %b, %H:%M")
    except ValueError:
        stamp = str(ev["captured_at"])
    parts = [stamp, app_label(ev.get("application", "")), ev.get("window_title", ""), site_of(ev.get("url") or "")]
    return " · ".join(p for p in parts if p)


def day_label(iso_day: str) -> str:
    try:
        d = date.fromisoformat(iso_day)
    except ValueError:
        return iso_day
    return d.strftime("%a %d %b") if d.year == date.today().year else d.strftime("%d %b %Y")


def source_title(ev) -> str:
    """What to call where an excerpt came from: the app for a screen reading, else the source's name."""
    if ev.get("channel") == "screen" and ev.get("application"):
        from .activity import app_label
        return app_label(ev["application"])
    return ev.get("source", "Source")


def short_digest(digest: str) -> str:
    return f"{digest[:8]}…{digest[-8:]}" if len(digest) > 20 else digest


def keys(sequence) -> str:
    return QKeySequence(sequence).toString(QKeySequence.SequenceFormat.NativeText)


def shortcut(sequence: str, widget: QWidget, slot) -> QShortcut:
    """A shortcut that only fires while ``widget`` has focus."""
    sc = QShortcut(QKeySequence(sequence), widget)
    sc.setContext(Qt.ShortcutContext.WidgetShortcut)
    sc.activated.connect(slot)
    return sc


def clip(label: QLabel) -> QLabel:
    """Let a long unbroken value (a path, a query) shrink instead of widening the window."""
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    label.setMinimumWidth(0)
    return label


def announce(widget: QWidget):
    try:
        from PySide6.QtGui import QAccessible, QAccessibleEvent

        QAccessible.updateAccessibility(QAccessibleEvent(widget, QAccessible.Event.NameChanged))
    except Exception:  # accessibility bridge unavailable on this platform
        pass


# ---------------------------------------------------------------- theme


def apply_theme(app: QApplication):
    forced = os.environ.get("TASET_THEME")
    dark = forced == "dark"
    if forced not in ("light", "dark"):
        hints = app.styleHints()
        if hasattr(hints, "colorScheme"):
            dark = hints.colorScheme() == Qt.ColorScheme.Dark
    THEME.clear()
    THEME.update(DARK if dark else LIGHT)
    c = {k: QColor(v) for k, v in THEME.items()}
    pal = QPalette()
    roles = {
        QPalette.ColorRole.Window: c["canvas"],
        QPalette.ColorRole.WindowText: c["ink"],
        QPalette.ColorRole.Base: c["field"],
        QPalette.ColorRole.AlternateBase: c["surface"],
        QPalette.ColorRole.Text: c["ink"],
        QPalette.ColorRole.Button: c["surface"],
        QPalette.ColorRole.ButtonText: c["ink"],
        QPalette.ColorRole.Highlight: c["accent"],
        QPalette.ColorRole.HighlightedText: c["on_accent"],
        QPalette.ColorRole.ToolTipBase: c["ink"],
        QPalette.ColorRole.ToolTipText: c["canvas"],
        QPalette.ColorRole.PlaceholderText: c["muted"],
        QPalette.ColorRole.Link: c["accent"],
        QPalette.ColorRole.Mid: c["line_strong"],
        QPalette.ColorRole.Midlight: c["line"],
        QPalette.ColorRole.Light: c["surface"],
        QPalette.ColorRole.Dark: c["line_strong"],
    }
    for role, color in roles.items():
        pal.setColor(role, color)
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, c["muted"])
    app.setPalette(pal)
    sheet = STYLESHEET.read_text(encoding="utf-8") if STYLESHEET.exists() else ""
    app.setStyleSheet(re.sub(r"@([a-z_]+)", lambda m: THEME.get(m.group(1), m.group(0)), sheet))


# ---------------------------------------------------------------- Mira


def _alpha_box(image: QImage, n=64):
    small = image.scaled(n, n, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)
    left, top, right, bottom = n, n, -1, -1
    for y in range(n):
        for x in range(n):
            if small.pixelColor(x, y).alpha() > 40:
                left, right = min(left, x), max(right, x)
                top, bottom = min(top, y), max(bottom, y)
    if right < 0:
        return None
    sx, sy = image.width() / n, image.height() / n
    return QRectF((left - 1) * sx, (top - 1) * sy, (right - left + 3) * sx, (bottom - top + 3) * sy)


class MiraSprite:
    """Four frames: 0 attentive, 1 blink, 2 and 3 working/looking."""

    _frames: list[QImage] | None = None
    _cache: dict = {}

    @classmethod
    def frames(cls) -> list[QImage]:
        if cls._frames is None:
            cls._frames = []
            image = QImage(str(SPRITE))
            if not image.isNull():
                image = image.convertToFormat(QImage.Format.Format_ARGB32)
                w, h = image.width() // 2, image.height() // 2
                quads = [image.copy(x * w, y * h, w, h) for y in (0, 1) for x in (0, 1)]
                boxes = [_alpha_box(q) for q in quads]
                if all(b is not None for b in boxes):
                    bw = max(b.width() for b in boxes)
                    bh = max(b.height() for b in boxes)
                    for q, b in zip(quads, boxes):
                        rect = QRect(
                            int(b.center().x() - bw / 2), int(b.center().y() - bh / 2), int(bw), int(bh)
                        )
                        cls._frames.append(q.copy(rect))
                else:
                    cls._frames = quads
        return cls._frames

    @classmethod
    def pixmap(cls, frame: int, height: int, dpr: float) -> QPixmap:
        key = (frame, height, round(dpr, 2))
        if key not in cls._cache:
            frames = cls.frames()
            if frames:
                img = frames[frame % len(frames)].scaledToHeight(
                    max(1, int(height * dpr)), Qt.TransformationMode.SmoothTransformation
                )
                pm = QPixmap.fromImage(img)
            else:
                pm = cls._fallback(height, dpr)
            pm.setDevicePixelRatio(dpr)
            cls._cache[key] = pm
        return cls._cache[key]

    @staticmethod
    def _fallback(height, dpr) -> QPixmap:
        size = max(1, int(height * dpr))
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(THEME["accent_soft"]))
        p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.22, size * 0.22)
        p.setPen(QColor(THEME["accent"]))
        f = QFont(display_family())
        f.setPixelSize(int(size * 0.5))
        p.setFont(f)
        p.drawText(QRect(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, "M")
        p.end()
        return pm

    @classmethod
    def icon(cls) -> QIcon:
        icon = QIcon()
        for side in (32, 64, 128, 256):
            canvas = QPixmap(side, side)
            canvas.fill(Qt.GlobalColor.transparent)
            art = cls.pixmap(0, side, 1.0)
            p = QPainter(canvas)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawPixmap((side - art.width()) // 2, 0, art)
            p.end()
            icon.addPixmap(canvas)
        return icon


class MiraView(QLabel):
    """Mira, small and quiet. She blinks now and then and looks down while working."""

    MOODS = {"idle": 0, "attentive": 0, "working": 2, "noticing": 3}

    def __init__(self, height=72, animate=True, parent=None):
        super().__init__(parent)
        self._height = height
        self._mood = "idle"
        self._blink = False
        self.setAccessibleName("Mira")
        self.setAccessibleDescription("Mira, your workspace apprentice, holding her notebook")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._timer = None
        if animate and not REDUCE_MOTION and MiraSprite.frames():
            self._timer = QTimer(self)
            self._timer.setSingleShot(True)
            self._timer.timeout.connect(self._tick)
            self._schedule()
        self._render()

    def set_mood(self, mood: str):
        if mood != self._mood:
            self._mood = mood
            self._render()

    def _schedule(self):
        self._timer.start(random.randint(3800, 7600))

    def _tick(self):
        if self._blink:
            self._blink = False
            self._schedule()
        else:
            self._blink = self.isVisible() and self._mood != "working"
            self._timer.start(130)
        self._render()

    def _render(self):
        frame = 1 if self._blink else self.MOODS.get(self._mood, 0)
        dpr = self.devicePixelRatioF() or 1.0
        pm = MiraSprite.pixmap(frame, self._height, dpr)
        self.setPixmap(pm)
        self.setFixedSize(QSize(int(pm.width() / dpr) + 2, self._height + 2))

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange) and not MiraSprite.frames():
            MiraSprite._cache.clear()
            self._render()


# ---------------------------------------------------------------- small widgets


class Switch(QAbstractButton):
    """An accessible on/off switch. Space toggles; the change is reported via ``clicked``."""

    def __init__(self, name: str, description: str = "", parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(name)
        self.setAccessibleDescription(description)
        self.setToolTip(name)

    def sizeHint(self):
        return QSize(48, 30)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(4, (self.height() - 22) / 2, 40, 22)
        color = QColor(THEME["accent"] if self.isChecked() else THEME["line_strong"])
        if not self.isEnabled():
            color.setAlphaF(0.45)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawRoundedRect(track, 11, 11)
        knob_x = track.right() - 19 if self.isChecked() else track.left() + 3
        p.setBrush(QColor(THEME["surface"] if not self.isChecked() else THEME["on_accent"]))
        p.drawEllipse(QRectF(knob_x, track.top() + 3, 16, 16))
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(THEME["accent"]), 2))
            p.drawRoundedRect(track.adjusted(-3, -3, 3, 3), 14, 14)
        p.end()


class FlowLayout(QLayout):
    def __init__(self, parent=None, spacing=6):
        super().__init__(parent)
        self._items = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _arrange(self, rect, test):
        x, y, line = rect.x(), rect.y(), 0
        for item in self._items:
            hint = item.sizeHint()
            if x + hint.width() > rect.right() + 1 and line > 0:
                x = rect.x()
                y += line + self._spacing
                line = 0
            if not test:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._spacing
            line = max(line, hint.height())
        return y + line - rect.y()


class Split(QSplitter):
    """A splitter that stacks its panes vertically when it gets narrow."""

    def __init__(self, breakpoint=760, sizes=(1, 1), parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._breakpoint = breakpoint
        self._ratio = sizes
        self.setChildrenCollapsible(False)

    def resizeEvent(self, event):
        want = Qt.Orientation.Vertical if event.size().width() < self._breakpoint else Qt.Orientation.Horizontal
        if want != self.orientation():
            self.setOrientation(want)
            total = event.size().width() if want == Qt.Orientation.Horizontal else event.size().height()
            whole = sum(self._ratio)
            self.setSizes([int(total * r / whole) for r in self._ratio])
        super().resizeEvent(event)


def scrolled(widget: QWidget, clear=False) -> QScrollArea:
    """Vertical scrolling; ``clear`` keeps the parent card's surface showing through."""
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    widget.setObjectName("Clear" if clear else (widget.objectName() or "ScrollBody"))
    area.setWidget(widget)
    if clear:
        area.viewport().setAutoFillBackground(False)
        area.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget#Clear { background: transparent; }")
    return area


# ---------------------------------------------------------------- delegates

BADGE = Qt.ItemDataRole.UserRole + 1
BODY = Qt.ItemDataRole.UserRole + 2
META = Qt.ItemDataRole.UserRole + 3
TONE = Qt.ItemDataRole.UserRole + 4
KEY = Qt.ItemDataRole.UserRole + 5


class NavButton(QAbstractButton):
    """One sidebar row. A real button, so VoiceOver, Switch Control and the keyboard can press it."""

    GAP = 14

    def __init__(self, label, first_of_group=False):
        super().__init__()
        self.setText(label)
        self.setAccessibleName(label)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.gap = self.GAP if first_of_group else 0
        self.badge = None
        self._by_keyboard = False

    def sizeHint(self):
        return QSize(160, QFontMetrics(self.font()).height() + 20 + self.gap)

    def set_badge(self, count, spoken):
        self.badge = count or None
        self.setAccessibleName(spoken)
        self.update()

    def focusInEvent(self, event):
        self._by_keyboard = event.reason() != Qt.FocusReason.MouseFocusReason
        super().focusInEvent(event)

    def keyPressEvent(self, event):
        step = {Qt.Key.Key_Up: -1, Qt.Key.Key_Down: 1}.get(event.key())
        nav = self.parentWidget()
        if step and isinstance(nav, Nav):
            nav.step(self, step)
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        full = QRectF(self.rect())
        if self.gap:
            p.setPen(QPen(QColor(THEME["line_strong"]), 1))
            y = full.top() + self.gap / 2
            p.drawLine(QPointF(full.left() + 20, y), QPointF(full.right() - 20, y))
            full.setTop(full.top() + self.gap)
        rect = full.adjusted(8, 2, -8, -2)
        selected = self.isChecked()
        hover = self.underMouse()
        if selected or hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(THEME["selected" if selected else "hover"]))
            p.drawRoundedRect(rect, 8, 8)
        if selected:
            p.setBrush(QColor(THEME["accent"]))
            p.drawRoundedRect(QRectF(rect.left() + 4, rect.top() + 9, 3, rect.height() - 18), 1.5, 1.5)
        if self.hasFocus() and self._by_keyboard:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(THEME["accent"]), 1.5))
            p.drawRoundedRect(rect.adjusted(0.75, 0.75, -0.75, -0.75), 8, 8)
        f = QFont(self.font())
        f.setWeight(QFont.Weight.DemiBold if selected else QFont.Weight.Normal)
        p.setFont(f)
        p.setPen(QColor(THEME["ink" if selected else "ink_soft"]))
        text_rect = rect.adjusted(18, 0, -10, 0)
        p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        badge = self.badge
        if badge:
            small = font(0.8, QFont.Weight.DemiBold)
            fm = QFontMetrics(small)
            label = str(badge)
            w = max(20, fm.horizontalAdvance(label) + 12)
            pill = QRectF(text_rect.right() - w, rect.center().y() - 9, w, 18)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(THEME["accent"]))
            p.drawRoundedRect(pill, 9, 9)
            p.setFont(small)
            p.setPen(QColor(THEME["on_accent"]))
            p.drawText(pill, Qt.AlignmentFlag.AlignCenter, label)
        p.end()


class Nav(QWidget):
    """The sidebar's page list: one button per page, exactly one selected. A hairline splits daily pages
    (Today to Search) from setup pages (Sources onwards)."""

    GROUP_START = 4
    currentRowChanged = Signal(int)

    def __init__(self, labels):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        self.buttons = []
        self._row = -1
        for i, label in enumerate(labels):
            b = NavButton(label, first_of_group=i == self.GROUP_START)
            b.clicked.connect(lambda _=False, i=i: self.setCurrentRow(i))
            v.addWidget(b)
            self.buttons.append(b)

    def setFont(self, f):
        super().setFont(f)
        for b in self.buttons:
            b.setFont(f)

    def button(self, row):
        return self.buttons[row]

    def currentRow(self):
        return self._row

    def setCurrentRow(self, row):
        had_focus = any(b.hasFocus() for b in self.buttons)
        for i, b in enumerate(self.buttons):
            b.setChecked(i == row)  # a second press on the selected page keeps it selected
        if had_focus and 0 <= row < len(self.buttons) and not self.buttons[row].hasFocus():
            self.buttons[row].setFocus(Qt.FocusReason.OtherFocusReason)  # the focus ring follows the page
        if row != self._row:
            self._row = row
            self.currentRowChanged.emit(row)

    def step(self, button, by):
        row = max(0, min(len(self.buttons) - 1, self.buttons.index(button) + by))
        self.buttons[row].setFocus(Qt.FocusReason.TabFocusReason)
        self.setCurrentRow(row)


class CardDelegate(QStyledItemDelegate):
    """Title, one line of body text and a meta line, drawn on the theme colours."""

    def _fonts(self, option):
        title = QFont(option.font)
        title.setWeight(QFont.Weight.DemiBold)
        small = font(0.86)
        return title, QFont(option.font), small

    def sizeHint(self, option, index):
        title, body, small = self._fonts(option)
        h = QFontMetrics(title).height() + QFontMetrics(small).height() + 26
        if index.data(BODY):
            h += QFontMetrics(body).height() + 3
        return QSize(option.rect.width(), h)

    def paint(self, p, option, index):
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(option.rect)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        inner = rect.adjusted(5, 3, -5, -3)
        if selected or hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(THEME["selected" if selected else "hover"]))
            p.drawRoundedRect(inner, 8, 8)
        if selected:
            p.setBrush(QColor(THEME["accent"]))
            p.drawRoundedRect(QRectF(inner.left() + 3, inner.top() + 10, 3, inner.height() - 20), 1.5, 1.5)
            widget = option.widget
            if widget is not None and widget.hasFocus():
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(THEME["accent"]), 1.5))
                p.drawRoundedRect(inner.adjusted(0.75, 0.75, -0.75, -0.75), 8, 8)
        title_f, body_f, small_f = self._fonts(option)
        x = inner.left() + 14
        width = int(inner.width() - 26)
        y = inner.top() + 9
        for text, f, color in (
            (index.data(), title_f, THEME["ink"]),
            (index.data(BODY), body_f, THEME["ink_soft"]),
            (index.data(META), small_f, THEME.get(index.data(TONE) or "muted", THEME["muted"])),
        ):
            if not text:
                continue
            fm = QFontMetrics(f)
            p.setFont(f)
            p.setPen(QColor(color))
            line = fm.elidedText(" ".join(str(text).split()), Qt.TextElideMode.ElideRight, width)
            p.drawText(QRectF(x, y, width, fm.height()), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, line)
            y += fm.height() + 3
        if not selected and index.row() < index.model().rowCount() - 1:
            p.setPen(QPen(QColor(THEME["line"]), 1))
            p.drawLine(int(x), int(rect.bottom()), int(rect.right() - 12), int(rect.bottom()))
        p.restore()


def card_item(title, body="", meta="", tone="muted", key=None) -> QListWidgetItem:
    item = QListWidgetItem(title)
    item.setData(BODY, body)
    item.setData(META, meta)
    item.setData(TONE, tone)
    item.setData(KEY, key)
    spoken = ". ".join(x for x in (title, body, meta) if x)
    item.setData(Qt.ItemDataRole.AccessibleTextRole, spoken)
    item.setToolTip(body[:400] if body else title)
    return item


def card_list(name: str) -> QListWidget:
    lst = QListWidget()
    lst.setItemDelegate(CardDelegate(lst))
    lst.setAccessibleName(name)
    lst.setMouseTracking(True)
    lst.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    lst.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    lst.setUniformItemSizes(False)
    lst.setSpacing(0)
    lst.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    return lst


# ---------------------------------------------------------------- background work


class JobSignals(QObject):
    done = Signal(int, object)
    failed = Signal(int, str)
    progress = Signal(int, str)


class ReadSignals(QObject):
    """Results of page reads, keyed by the page's name (see Window.background)."""
    done = Signal(object, object)
    failed = Signal(object, str)
    progress = Signal(object, str)


class Job(QRunnable):
    """Runs ``fn(store, progress)`` against a Store opened on the worker thread."""

    def __init__(self, ident, home, workspace, fn, signals):
        super().__init__()
        self.ident, self.home, self.workspace, self.fn, self.signals = ident, home, workspace, fn, signals
        self.setAutoDelete(True)

    def run(self):
        try:
            store = Store(self.home, self.workspace)
        except Exception as exc:
            self.signals.failed.emit(self.ident, str(exc) or exc.__class__.__name__)
            return
        try:
            result = self.fn(store, lambda text: self.signals.progress.emit(self.ident, text))
        except Exception as exc:
            self.signals.failed.emit(self.ident, str(exc) or exc.__class__.__name__)
        else:
            self.signals.done.emit(self.ident, result)
        finally:
            store.db.close()


def import_files(paths, agent, restore=False):
    def work(store, progress):
        results = []
        for number, raw in enumerate(paths, 1):
            name = Path(raw).name
            counter = f" ({number} of {len(paths)})" if len(paths) > 1 else ""
            progress(f"Reading {name}{counter}…")
            try:
                if store.setting("capture", "on") != "on":
                    raise ValueError("imports paused")
                path, kind, spans = read_input(raw)
                progress(f"Indexing {name}{counter}…")
                result = store.ingest(Path(path).name, spans, path, agent, kind, restore=restore)
                results.append({"name": name, "path": raw, "result": result})
            except Exception as exc:
                results.append({"name": name, "path": raw, "error": str(exc) or exc.__class__.__name__})
        return results

    return work


# ---------------------------------------------------------------- evidence


class EvidenceView(QWidget):
    """One excerpt opened fresh from the store, with its provenance."""

    def __init__(self, window, correctable=True, parent=None, timeline_link=True):
        super().__init__(parent)
        self.w = window
        self.timeline_link = timeline_link
        self.evidence = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack)

        empty = QWidget()
        ev = QVBoxLayout(empty)
        ev.addStretch(1)
        hint = text_label("Select a result to open its evidence.", "Muted")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ev.addWidget(hint)
        ev.addStretch(2)
        self.stack.addWidget(empty)

        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        v.addWidget(section("Evidence"))
        self.title = heading("", 2)
        self.title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self.title)
        self.chips = QHBoxLayout()
        self.chips.setSpacing(6)
        v.addLayout(self.chips)
        self.meta = text_label("", "Meta", 0.9, selectable=True)
        v.addWidget(self.meta)
        self.text = QTextBrowser()
        self.text.setObjectName("Evidence")
        self.text.setOpenLinks(False)
        self.text.setAccessibleName("Excerpt text")
        self.text.setFont(font(1.04))
        self.text.setMinimumHeight(140)
        v.addWidget(self.text, 1)
        cite_row = QHBoxLayout()
        self.citation = QLabel()
        self.citation.setObjectName("Path")
        self.citation.setFont(mono())
        self.citation.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self.citation.setAccessibleName("Citation")
        clip(self.citation)
        cite_row.addWidget(self.citation, 1)
        self.copy = button("Copy citation", "quiet", self.copy_citation)
        cite_row.addWidget(self.copy)
        self.correct = button("Correct excerpt…", None, self.correct_excerpt,
                              tip="Replace this excerpt in a new revision of its source")
        self.correct.setVisible(correctable)
        cite_row.addWidget(self.correct)
        v.addLayout(cite_row)
        self.original = button("Open original recording folder", None, self.open_original)
        v.addWidget(self.original)
        self.frame_button = button("View captured window image", None, self.show_frame)
        v.addWidget(self.frame_button)
        self.audio_button = button("Play original audio excerpt", None, self.play_audio)
        v.addWidget(self.audio_button)
        self.in_timeline = button("Show in timeline", None, self.show_in_timeline,
                                  tip="Open this moment in its day, beside what else was recorded around it")
        v.addWidget(self.in_timeline)
        self.stack.addWidget(body)

        self.error = QWidget()
        er = QVBoxLayout(self.error)
        er.addStretch(1)
        self.error_text = text_label("", "Muted")
        self.error_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        er.addWidget(self.error_text)
        er.addStretch(2)
        self.stack.addWidget(self.error)

    def clear(self):
        self.evidence = None
        self.stack.setCurrentIndex(0)

    def open(self, citation):
        ok, ev = self.w.attempt(lambda: self.w.call("evidence", citation=citation), quiet=True)
        if not ok:
            self.evidence = None
            self.error_text.setText(explain(ev))
            self.stack.setCurrentIndex(2)
            return False
        self.show_evidence(ev)
        return True

    def show_evidence(self, ev):
        self.evidence = ev
        self.title.setText(source_title(ev))
        self.title.setAccessibleName(ev.get("source", "Source"))
        clear_layout(self.chips)
        kind = ev.get("kind")
        self.original.setVisible(kind == "meeting")
        self.frame_button.setVisible(kind == "meeting" and bool(ev.get("frame")))
        self.in_timeline.setVisible(self.timeline_link and bool(ev.get("recorded_at") or ev.get("captured_at")))
        self.audio_button.setVisible(sys.platform in ("darwin", "win32") and kind == "meeting"
                                     and ev.get("channel") in ("microphone", "system")
                                     and isinstance(ev.get("start_ms"), int))
        if kind:
            self.chips.addWidget(chip({"window": "Screen", "text": "Document"}.get(kind, kind.capitalize())))
        if (ev.get("revision") or 1) > 1:
            self.chips.addWidget(chip(f"Edited · version {ev['revision']}"))
        if ev.get("corrected"):
            self.chips.addWidget(chip("Corrected by you", "warn"))
        if ev.get("role"):
            self.chips.addWidget(chip(str(ev["role"]).capitalize()))
        self.chips.addStretch(1)
        parts = [place(ev)]
        if isinstance(ev.get("start_ms"), (int, float)):
            seconds = int(ev["start_ms"] // 1000)
            parts.append(f"at {seconds // 60}:{seconds % 60:02d}")
        recorded_at = ev.get("recorded_at") or ev.get("captured_at")
        if recorded_at and ev.get("channel") != "screen":  # a screen reading's place already says when
            parts.append(f"recorded {local_stamp(recorded_at)}")
        if ev.get("indexed_at") and ev.get("channel") != "screen":
            parts.append(f"saved {when(ev['indexed_at'])}")
        if ev.get("task"):
            parts.append(f"applies to task “{ev['task']}”")
        if ev.get("expires"):
            parts.append(f"until {when(ev['expires'])}")
        self.meta.setText(" · ".join(p for p in parts if p))
        self.text.setPlainText(ev.get("text", ""))
        self.citation.setText(ev.get("citation", ""))
        self.citation.setToolTip(ev.get("citation", ""))
        self.citation.setAccessibleName(f"Citation {ev.get('citation', '')}")
        self.stack.setCurrentIndex(1)

    def play_audio(self):
        from .audio_preview import play
        if self.evidence:
            self.w.attempt(lambda: play(self, self.w.store, self.evidence["citation"]))

    def show_frame(self):
        from .meeting import original_image
        from PySide6.QtGui import QImageReader, QPixmap
        ok, path = self.w.attempt(lambda: original_image(self.w.store, self.evidence["citation"]))
        if ok:
            reader = QImageReader(str(path))
            size = reader.size()
            if not size.isValid() or size.width() * size.height() > 36000000:
                self.w.say("The original image could not be read.")
                return
            reader.setScaledSize(size.scaled(960, 720, Qt.AspectRatioMode.KeepAspectRatio))
            image = reader.read()
            if image.isNull():
                self.w.say("The original image could not be decoded.")
                return
            dialog = QDialog(self)
            dialog.setWindowTitle("Captured window · " + self.evidence.get("captured_at", ""))
            label = QLabel(dialog)
            label.setPixmap(QPixmap.fromImage(image))
            QVBoxLayout(dialog).addWidget(label)
            dialog.exec()

    def show_in_timeline(self):
        if self.evidence:
            at = self.evidence.get("recorded_at") or self.evidence.get("captured_at")
            self.w.timeline.reveal(self.evidence["citation"], at)

    def open_original(self):
        from .meeting import original_folder
        if self.evidence:
            ok, path = self.w.attempt(lambda: original_folder(self.w.store, self.evidence["citation"]))
            if ok:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def copy_citation(self):
        if self.evidence:
            QGuiApplication.clipboard().setText(self.evidence["citation"])
            self.w.say("Citation copied.")

    def correct_excerpt(self):
        if not self.evidence:
            return
        dialog = CorrectionDialog(self, self.evidence)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        ok, _ = self.w.attempt(
            lambda: self.w.call("correct", citation=self.evidence["citation"], text=dialog.value())
        )
        if ok:
            self.w.say(f"Saved your correction as a new revision of “{self.evidence['source']}”.", tone="accent")
            self.w.refresh()
            self.w.memory.rerun()


class CorrectionDialog(QDialog):
    LIMIT = 1200

    def __init__(self, parent, evidence):
        super().__init__(parent)
        self.setWindowTitle("Correct excerpt")
        self.setModal(True)
        self.resize(580, 420)
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 22, 24, 18)
        v.setSpacing(10)
        v.addWidget(heading("Correct this excerpt", 2))
        v.addWidget(
            text_label(
                f"Your text replaces this excerpt in a new revision of “{evidence['source']}”. "
                "Citations to the earlier revision stop resolving, and drafts that cite it become stale."
            )
        )
        self.edit = QPlainTextEdit(evidence.get("text", ""))
        self.edit.setAccessibleName("Corrected excerpt")
        self.edit.setTabChangesFocus(True)
        v.addWidget(self.edit, 1)
        self.count = text_label("", "Meta", 0.86)
        v.addWidget(self.count)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.save = buttons.button(QDialogButtonBox.StandardButton.Save)
        self.save.setText("Save correction")
        self.save.setProperty("role", "primary")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        v.addWidget(buttons)
        self.edit.textChanged.connect(self._count)
        self._count()
        self.edit.setFocus()

    def value(self):
        return self.edit.toPlainText().strip()

    def _count(self):
        n = len(self.value())
        self.count.setText(f"{n} of {self.LIMIT} characters")
        self.save.setEnabled(0 < n <= self.LIMIT and self.value() != "")


class EvidenceDialog(QDialog):
    def __init__(self, window, citations, title="Evidence"):
        super().__init__(window)
        self.setWindowTitle(title)
        self.resize(660, 560)
        v = QVBoxLayout(self)
        v.setContentsMargins(22, 20, 22, 16)
        v.setSpacing(14)
        body = QWidget()
        inner = QVBoxLayout(body)
        inner.setContentsMargins(0, 0, 6, 0)
        inner.setSpacing(22)
        for number, citation in enumerate(citations):
            if number:
                inner.addWidget(divider())
            view = EvidenceView(window, correctable=False)
            view.open(citation)
            view.setMinimumHeight(260)
            inner.addWidget(view)
        v.addWidget(scrolled(body), 1)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        v.addWidget(close)


# ---------------------------------------------------------------- empty state


class EmptyState(QWidget):
    def __init__(self, title, body, mira=0, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 24, 24, 24)
        v.setSpacing(12)
        v.addStretch(1)
        self.mira = None
        if mira:
            self.mira = MiraView(mira)
            v.addWidget(self.mira, 0, Qt.AlignmentFlag.AlignHCenter)
            v.addSpacing(4)
        self.title = heading(title, 2)
        self.title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        v.addWidget(self.title)
        self.body = text_label(body)
        self.body.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.body.setMaximumWidth(480)
        v.addWidget(self.body, 0, Qt.AlignmentFlag.AlignHCenter)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(10)
        self.actions.addStretch(1)
        self.actions.addStretch(1)
        v.addSpacing(6)
        v.addLayout(self.actions)
        v.addStretch(2)

    def add(self, widget):
        self.actions.insertWidget(self.actions.count() - 1, widget)
        return widget


# ---------------------------------------------------------------- pages


class Page(QWidget):
    def __init__(self, window, title, lede):
        super().__init__()
        self.w = window
        self.setObjectName("Page")
        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(36, 28, 36, 20)
        self.outer.setSpacing(12)
        self.outer.addWidget(heading(title, 1))
        self.lede = text_label(lede, "Lede", 1.02)
        self.lede.setMaximumWidth(720)
        self.outer.addWidget(self.lede)
        self.outer.addSpacing(4)

    def update_state(self, state):
        pass


class MemoryPage(Page):
    ONBOARD, READY, RESULTS, NONE = range(4)

    def __init__(self, window):
        super().__init__(
            window,
            "Search",
            "Search what you have given me. Every answer opens to the exact excerpt it came from.",
        )
        self.last_query = ""
        self.hits = []

        self.bar = QWidget()
        bar = QHBoxLayout(self.bar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(8)
        self.query = QLineEdit()
        self.query.setObjectName("Search")
        self.query.setFont(font(1.08))
        self.query.setPlaceholderText("Search your sources: names, decisions, numbers…")
        self.query.setMaxLength(500)
        self.query.setClearButtonEnabled(True)
        self.query.setAccessibleName("Search workspace memory")
        self.query.returnPressed.connect(self.search)
        bar.addWidget(self.query, 1)
        self.scope = QComboBox()
        self.scope.setAccessibleName("Search within")
        for label, value in (("Everything", None), ("Screen", "screen"), ("Your microphone", "microphone"),
                             ("Meeting output", "system"), ("Notes", "note")):
            self.scope.addItem(label, value)
        self.scope.currentIndexChanged.connect(lambda _i: self.rerun())
        bar.addWidget(self.scope)
        self.go = button("Search", "primary", self.search, tip=f"Search ({keys('Return')})")
        bar.addWidget(self.go)
        self.outer.addWidget(self.bar)

        self.brief = QWidget()
        br = QHBoxLayout(self.brief)
        br.setContentsMargins(2, 0, 0, 0)
        br.setSpacing(8)
        br.addWidget(text_label("Turn this search into a cited brief for", "Meta", 0.92, wrap=False))
        self.destination = QComboBox()
        self.destination.setAccessibleName("Brief destination")
        self.destination.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        br.addWidget(self.destination)
        self.prepare = button("Prepare draft", None, self.prepare_brief,
                              tip="Prepare a probation draft you review before anything is written")
        br.addWidget(self.prepare)
        br.addStretch(1)
        self.outer.addWidget(self.brief)

        self.stack = QStackedWidget()
        self.outer.addWidget(self.stack, 1)

        # Onboarding: shown only while the workspace holds no sources.
        onboard = QWidget()
        ov = QVBoxLayout(onboard)
        ov.setContentsMargins(0, 12, 0, 24)
        ov.addStretch(1)
        panel = card()
        panel.setMaximumWidth(780)
        pv = QHBoxLayout(panel)
        pv.setContentsMargins(32, 34, 32, 34)
        pv.setSpacing(32)
        self.onboard_mira = MiraView(154)
        pv.addWidget(self.onboard_mira, 0, Qt.AlignmentFlag.AlignVCenter)
        steps = QVBoxLayout()
        steps.setSpacing(12)
        steps.addWidget(heading("Start your memory with Mira", 1))
        steps.addWidget(text_label(
            "Bring in a document, an agent session, or a note. "
            "Mira can find the passage you need and show you where it came from."
        ))
        steps.addWidget(text_label("Each source starts private. You choose what your agents can read.", "Meta", 0.96))
        steps.addSpacing(6)
        acts = QHBoxLayout()
        acts.setSpacing(10)
        self.onboard_import = button("Import a file…", "primary", lambda: self.w.sources.choose_files(),
                                     tip=f"Import a file ({keys(QKeySequence.StandardKey.Open)})")
        self.onboard_note = button("Write a note", None, lambda: self.w.sources.focus_note(),
                                   tip=f"Write a note ({keys(QKeySequence.StandardKey.New)})")
        acts.addWidget(self.onboard_import)
        acts.addWidget(self.onboard_note)
        acts.addStretch(1)
        steps.addLayout(acts)
        self.onboard_paused = text_label("", "Meta", 0.9)
        steps.addWidget(self.onboard_paused)
        steps.addStretch(1)
        pv.addLayout(steps, 1)
        ov.addWidget(panel, 0, Qt.AlignmentFlag.AlignHCenter)
        ov.addStretch(2)
        self.stack.addWidget(scrolled(onboard))

        # Ready: real counts and the most recent sources.
        ready = QWidget()
        rv = QVBoxLayout(ready)
        rv.setContentsMargins(2, 18, 0, 0)
        rv.setSpacing(8)
        self.ready_title = heading("", 2)
        rv.addWidget(self.ready_title)
        self.ready_recent = text_label("", "Body")
        rv.addWidget(self.ready_recent)
        rv.addWidget(
            text_label(
                f"Press {keys(QKeySequence.StandardKey.Find)} to search from anywhere. "
                "Results open to their cited excerpt.",
                "Meta",
                0.92,
            )
        )
        rv.addStretch(1)
        self.stack.addWidget(ready)

        # Results with evidence.
        results = QWidget()
        res = QVBoxLayout(results)
        res.setContentsMargins(0, 4, 0, 0)
        res.setSpacing(8)
        head = QHBoxLayout()
        self.summary = clip(text_label("", "Meta", 0.92, wrap=False))
        head.addWidget(self.summary, 1)
        self.disputed = chip("Sources disagree. Compare the excerpts.", "warn")
        head.addWidget(self.disputed)
        res.addLayout(head)
        split = Split(820, (5, 6))
        self.list = card_list("Search results")
        self.list.currentRowChanged.connect(self.open_row)
        self.list.itemActivated.connect(lambda _item: self.evidence.text.setFocus())
        split.addWidget(self.list)
        holder = card()
        hv = QVBoxLayout(holder)
        hv.setContentsMargins(22, 18, 22, 16)
        self.evidence = EvidenceView(self.w)
        hv.addWidget(self.evidence)
        split.addWidget(holder)
        split.setSizes([430, 520])
        res.addWidget(split, 1)
        self.stack.addWidget(results)

        none = EmptyState("No matching evidence", "", mira=0)
        self.none = none
        self.stack.addWidget(none)

    def update_state(self, state):
        sources = state.get("sources", [])
        has = bool(sources)
        self.bar.setVisible(has)
        self.brief.setVisible(has)
        self.lede.setVisible(has)
        paused = state.get("capture", "on") != "on"
        self.onboard_import.setEnabled(not paused)
        self.onboard_note.setEnabled(not paused)
        self.onboard_paused.setText("Imports are paused. Resume them in Settings to add a source." if paused else "")
        self.onboard_paused.setVisible(paused)
        current = self.destination.currentData()
        self.destination.blockSignals(True)
        self.destination.clear()
        self.destination.addItem("Local workspace exports", "local")
        if state.get("destination"):
            from urllib.parse import urlsplit

            host = urlsplit(state["destination"]).netloc or state["destination"]
            self.destination.addItem(f"WebDAV · {host}", "webdav")
        index = self.destination.findData(current)
        self.destination.setCurrentIndex(max(0, index))
        self.destination.blockSignals(False)
        n = len(sources)
        self.ready_title.setText(f"{n} source{'s' if n != 1 else ''} in memory")
        names = [s["name"] for s in sources[:4]]
        more = f", and {n - 4} more" if n > 4 else ""
        self.ready_recent.setText("Most recent: " + ", ".join(names) + more + "." if names else "")
        if not has:
            self.stack.setCurrentIndex(self.ONBOARD)
        elif self.stack.currentIndex() == self.ONBOARD:
            self.stack.setCurrentIndex(self.READY)
        self.onboard_mira.set_mood("idle")

    def focus_search(self):
        if self.bar.isVisible():
            self.query.setFocus()
            self.query.selectAll()
        else:
            self.onboard_import.setFocus()

    def destination_value(self):
        return self.destination.currentData() or "local"

    def search(self, query=None, keep_row=0):
        query = (query if query is not None else self.query.text()).strip()
        if not query:
            self.query.setFocus()
            return
        channel = self.scope.currentData()
        ok, packet = self.w.attempt(lambda: self.w.store.search(query, limit=10, channel=channel))
        if not ok:
            return
        self.last_query = query
        self.hits = packet["items"]
        self.list.blockSignals(True)
        self.list.clear()
        for hit in self.hits:
            meta = place(hit) if hit.get("channel") == "screen" else f"{place(hit)} · revision {hit.get('revision', '?')}"
            if hit.get("corrected"):
                meta += " · corrected"
            self.list.addItem(card_item(source_title(hit), hit["text"], meta, key=hit["citation"]))
        self.list.blockSignals(False)
        self.disputed.setVisible(packet.get("status") == "disputed")
        if not self.hits:
            self.none.title.setText("No matching evidence")
            where = f" in {self.scope.currentText().lower()}" if channel else ""
            self.none.body.setText(
                f"Nothing{where} in this workspace mentions “{query}”. Try other words"
                + (", search everything" if channel else "")
                + ", or import the source that would."
            )
            self.stack.setCurrentIndex(self.NONE)
            self.w.say("No matching evidence.")
            return
        count = len(self.hits)
        self.summary.setText(f"{count} excerpt{'s' if count != 1 else ''} for “{query}”")
        self.stack.setCurrentIndex(self.RESULTS)
        self.list.setCurrentRow(min(keep_row, count - 1))
        self.w.say(f"{count} excerpt{'s' if count != 1 else ''} found.")

    def rerun(self):
        if self.last_query:
            self.search(self.last_query, keep_row=max(0, self.list.currentRow()))

    def open_row(self, row):
        if 0 <= row < len(self.hits):
            self.evidence.open(self.hits[row]["citation"])
        else:
            self.evidence.clear()

    def prepare_brief(self):
        query = self.query.text().strip()
        if not query:
            self.w.say("Type what the brief should cover first.", tone="danger")
            self.query.setFocus()
            return
        self.w.prepare_draft(query, self.destination_value(), None, self.prepare)


class SourcesPage(Page):
    def __init__(self, window):
        super().__init__(
            window,
            "Sources",
            "Only what you choose comes in. Each source stays private unless you share it with agents.",
        )
        self.importing = False
        body = QWidget()
        self.body = QVBoxLayout(body)
        self.body.setContentsMargins(0, 0, 6, 0)
        self.body.setSpacing(14)

        self.paused = card("Paused")
        pl = QHBoxLayout(self.paused)
        pl.setContentsMargins(16, 10, 10, 10)
        pl.addWidget(text_label("Imports are paused. Nothing new can be imported or noted.", "Body"), 1)
        pl.addWidget(button("Resume imports", None, lambda: self.w.set_setting("imports", "on")))
        self.body.addWidget(self.paused)

        self.cards = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.cards.setSpacing(14)

        imp = card()
        iv = QVBoxLayout(imp)
        iv.setContentsMargins(22, 20, 22, 20)
        iv.setSpacing(8)
        iv.addWidget(heading("Import a file", 3))
        iv.addWidget(
            text_label(
                "Text, Markdown, CSV, email, PDF, Word, Work Map exports, and Claude Code or Codex "
                "sessions (.jsonl). Images support local OCR on Mac and Windows. Mac also transcribes recordings. Up to "
                f"{MAX_BYTES // (1024 * 1024)} MiB each.",
                "Body",
                0.95,
            )
        )
        self.import_agent = QCheckBox("Let agents retrieve this file's excerpts")
        self.import_agent.setAccessibleName("Share imported file with agents")
        iv.addWidget(self.import_agent)
        iv.addStretch(1)
        row = QHBoxLayout()
        self.choose = button("Choose files…", "primary", self.choose_files,
                             tip=f"Import files ({keys(QKeySequence.StandardKey.Open)})")
        row.addWidget(self.choose)
        row.addWidget(text_label("or drop them on this window", "Meta", 0.9, wrap=False))
        row.addStretch(1)
        iv.addLayout(row)
        if sys.platform in ("darwin", "win32"):
            from .desktop_capture import MeetingDialog
            iv.addWidget(button("Record a meeting…", None, lambda: MeetingDialog(
                self.w, self.w.home, self.w.workspace).exec()))
            iv.addWidget(button("Index a saved meeting…", None, self.index_meeting))
        self.progress_text = text_label("", "Meta", 0.9)
        self.progress_text.setVisible(False)
        iv.addWidget(self.progress_text)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setAccessibleName("Import progress")
        self.progress.setVisible(False)
        iv.addWidget(self.progress)
        self.cards.addWidget(imp, 1)

        note = card()
        nv = QVBoxLayout(note)
        nv.setContentsMargins(22, 20, 22, 20)
        nv.setSpacing(8)
        nv.addWidget(heading("Write a note", 3))
        self.note_title = QLineEdit()
        self.note_title.setPlaceholderText("Title")
        self.note_title.setAccessibleName("Note title")
        self.note_title.setMaxLength(200)
        nv.addWidget(self.note_title)
        self.note_text = QPlainTextEdit()
        self.note_text.setPlaceholderText("What should I remember?")
        self.note_text.setAccessibleName("Note text")
        self.note_text.setTabChangesFocus(True)
        self.note_text.setMinimumHeight(96)
        nv.addWidget(self.note_text, 1)
        self.note_agent = QCheckBox("Let agents retrieve this note")
        self.note_agent.setAccessibleName("Share note with agents")
        nv.addWidget(self.note_agent)
        nrow = QHBoxLayout()
        self.save_note = button("Save note", "primary", self.save,
                                tip=f"Save note ({keys('Ctrl+Return')})")
        nrow.addWidget(self.save_note)
        nrow.addStretch(1)
        nv.addLayout(nrow)
        self.cards.addWidget(note, 1)
        self.body.addLayout(self.cards)
        for widget in (self.note_title, self.note_text):
            shortcut("Ctrl+Return", widget, self.save)
        self.note_title.textChanged.connect(self._note_ready)
        self.note_text.textChanged.connect(self._note_ready)

        self.body.addSpacing(6)
        head = QHBoxLayout()
        self.count = section("In memory")
        head.addWidget(self.count)
        head.addStretch(1)
        self.share = button("Share with agents", None, self.toggle_share)
        self.delete = button("Delete…", "danger", self.delete_source,
                             tip=f"Delete the selected source ({keys(QKeySequence.StandardKey.Delete)})")
        head.addWidget(self.share)
        head.addWidget(self.delete)
        self.body.addLayout(head)

        self.tree = QTreeWidget()
        self.tree.setAccessibleName("Sources in memory")
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["Name", "Revision", "Access"])
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        self.tree.itemExpanded.connect(self._expand)
        self.tree.setAlternatingRowColors(False)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setMinimumHeight(220)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(False)
        self.tree.currentItemChanged.connect(lambda *_: self._selection())
        for key in ("Del", "Backspace"):
            shortcut(key, self.tree, self.delete_source)
        self.body.addWidget(self.tree, 1)
        self.empty = text_label("No sources yet. Import a file or write a note to begin.", "Muted")
        self.body.addWidget(self.empty)
        self.outer.addWidget(scrolled(body), 1)
        self._note_ready()
        self._selection()

    def resizeEvent(self, event):
        narrow = event.size().width() < 760
        self.cards.setDirection(QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight)
        super().resizeEvent(event)

    def update_state(self, state):
        paused = state.get("capture", "on") != "on"
        self.paused.setVisible(paused)
        for widget in (self.choose, self.import_agent, self.note_title, self.note_text, self.note_agent):
            widget.setEnabled(not paused and not (self.importing and widget in (self.choose, self.import_agent)))
        self._note_ready()
        current = self.selected()
        current_id = current["id"] if current else None
        self.tree.blockSignals(True)
        self.tree.clear()
        restore = None
        from .activity import SOURCE_PREFIX
        everything = state.get("sources", [])
        readings = [src for src in everything if src["name"].startswith(SOURCE_PREFIX)]
        for src in everything:
            if src["name"].startswith(SOURCE_PREFIX):
                continue
            item = self._source_item(src)
            self.tree.addTopLevelItem(item)
            if src["id"] == current_id:
                restore = item
        if readings:
            # Continuous recording saves thousands of readings a day: one row holds them, filled on opening.
            shared = sum(1 for r in readings if r["agent"])
            group = QTreeWidgetItem([f"Screen recordings · {len(readings):,} readings", "",
                                     "Shared with agents" if shared == len(readings) else
                                     f"{shared:,} shared" if shared else "Private"])
            group.setToolTip(0, "Browse them by time in Timeline. Settings → Let agents read my recordings shares them.")
            group.setData(0, Qt.ItemDataRole.UserRole + 1, readings)
            group.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
            group.setFlags(group.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self.tree.addTopLevelItem(group)
        self.tree.blockSignals(False)
        if restore is not None:
            self.tree.setCurrentItem(restore)
        n = len(everything)
        parts = [f"{n - len(readings):,} source{'s' if n - len(readings) != 1 else ''}" if n > len(readings) else "",
                 f"{len(readings):,} screen reading{'s' if len(readings) != 1 else ''}" if readings else ""]
        self.count.setText("In memory · " + (" and ".join(p for p in parts if p) or "nothing yet"))
        self.count.setAccessibleName(self.count.text())
        self.tree.setVisible(n > 0)
        self.empty.setVisible(n == 0)
        self._selection()

    def _source_item(self, src):
        access = "Shared with agents" if src["agent"] else "Private"
        item = QTreeWidgetItem([src["name"], str(src["revision"]), access])
        item.setData(0, Qt.ItemDataRole.UserRole, src)
        item.setToolTip(0, src["name"])
        item.setData(0, Qt.ItemDataRole.AccessibleTextRole, f"{src['name']}, revision {src['revision']}, {access}")
        item.setForeground(2, QColor(THEME["accent"] if src["agent"] else THEME["muted"]))
        return item

    SHOWN_READINGS = 500

    def _expand(self, group):
        readings = group.data(0, Qt.ItemDataRole.UserRole + 1)
        if not readings or group.childCount():
            return
        for src in readings[:self.SHOWN_READINGS]:  # newest first
            group.addChild(self._source_item(src))
        if len(readings) > self.SHOWN_READINGS:
            more = QTreeWidgetItem([f"and {len(readings) - self.SHOWN_READINGS:,} earlier readings: open them in Timeline", "", ""])
            more.setFlags(more.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            group.addChild(more)

    def selected(self):
        item = self.tree.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    def _selection(self):
        src = self.selected()
        self.share.setEnabled(src is not None)
        self.delete.setEnabled(src is not None)
        label = "Make private" if src and src["agent"] else "Share with agents"
        self.share.setText(label)
        self.share.setAccessibleName(f"{label}: {src['name']}" if src else label)
        self.delete.setAccessibleName(f"Delete source {src['name']}" if src else "Delete source")

    def _note_ready(self):
        paused = self.w.state.get("capture", "on") != "on"
        self.save_note.setEnabled(
            not paused and bool(self.note_title.text().strip()) and bool(self.note_text.toPlainText().strip())
        )

    def focus_note(self):
        self.w.go("sources")
        self.note_title.setFocus()

    def index_meeting(self):
        if self.importing:
            self.w.say("An import is already running.")
            return
        folder = QFileDialog.getExistingDirectory(self, "Choose a Taset meeting folder")
        if not folder:
            return
        from . import meeting
        self._busy(True, "Indexing saved meeting…")

        def done(result):
            self._busy(False)
            self.w.refresh()
            message = f"{len(result['sources'])} searchable meeting sources."
            if result["warnings"]:
                QMessageBox.warning(self, "Meeting indexing", "\n".join([message, *result["warnings"]]))
            self.w.say(message)

        self.w.run_job("Indexing meeting", lambda store, _: meeting.index(store, folder), done,
                       lambda message: (self._busy(False), self.w.say(explain(message), tone="danger")))

    def choose_files(self):
        if self.w.state.get("capture", "on") != "on":
            self.w.go("sources")
            self.w.say(MESSAGES["imports paused"], tone="danger")
            return
        if self.importing:
            self.w.say("An import is already running.")
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Import into Taset Neo",
            str(Path.home()),
            "Supported sources (*.txt *.md *.markdown *.csv *.tsv *.eml *.pdf *.docx *.json *.jsonl "
            "*.png *.jpg *.jpeg *.heic *.tiff *.wav *.aiff *.aif *.m4a *.mp3 *.mp4 *.mov);;All files (*)",
        )
        if paths:
            self.import_paths(paths)

    def import_paths(self, paths, restore=False, agent=None):
        if self.importing:
            self.w.say("An import is already running.")
            return
        self.w.go("sources")
        agent = self.import_agent.isChecked() if agent is None else agent
        self._busy(True, "Starting import…")
        self.w.run_job(
            "Importing",
            import_files(list(paths), agent, restore),
            lambda results: self._imported(results, agent),
            lambda message: (self._busy(False), self.w.say(explain(message), tone="danger")),
            progress=lambda text: self._busy(True, text),
        )

    def _busy(self, on, text=""):
        self.importing = on
        self.progress.setVisible(on)
        self.progress_text.setVisible(on and bool(text))
        self.progress_text.setText(text)
        self.choose.setEnabled(not on and self.w.state.get("capture", "on") == "on")
        self.import_agent.setEnabled(not on)
        if on and text:
            self.w.say(text)

    def _imported(self, results, agent):
        self._busy(False)
        self.w.refresh()
        done = [r for r in results if "result" in r]
        deleted = [r for r in results if r.get("error") == DELETED_NOTICE]
        failed = [r for r in results if "error" in r and r not in deleted]
        lines = []
        for r in done:
            res = r["result"]
            if res.get("unchanged"):
                lines.append(f"{r['name']} is already in memory (revision {res['revision']}).")
            else:
                lines.append(f"Imported {r['name']} · revision {res['revision']}.")
        for r in failed:
            lines.append(f"{r['name']}: {explain(r['error'])}")
        if lines:
            self.w.say(" ".join(lines), tone="danger" if failed and not done else "accent")
        if len(failed) > 0 and len(results) > 1:
            QMessageBox.warning(self, "Some files were not imported", "\n".join(lines))
        if deleted:
            names = ", ".join(r["name"] for r in deleted)
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle("Import a deleted source again?")
            box.setText(f"You deleted {names} from this workspace earlier.")
            box.setInformativeText("Import it again as a new source? Its old citations stay unavailable.")
            again = box.addButton("Import again", QMessageBox.ButtonRole.AcceptRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(QMessageBox.StandardButton.Cancel)
            box.exec()
            if box.clickedButton() == again:
                QTimer.singleShot(0, lambda: self.import_paths([r["path"] for r in deleted], True, agent))

    def save(self):
        if not self.save_note.isEnabled():
            return
        title = self.note_title.text().strip()
        ok, result = self.w.attempt(
            lambda: self.w.call(
                "note", name=title, text=self.note_text.toPlainText(), agent=self.note_agent.isChecked()
            )
        )
        if not ok:
            return
        self.note_title.clear()
        self.note_text.clear()
        self.note_agent.setChecked(False)
        self.w.refresh()
        self.w.say(f"Saved “{title}” · revision {result.get('revision', 1)}.", tone="accent")

    def toggle_share(self):
        src = self.selected()
        if not src:
            return
        audience = "private" if src["agent"] else "agent"
        ok, _ = self.w.attempt(
            lambda: self.w.call("grant", source=src["id"], revision=src["revision"], audience=audience)
        )
        if ok:
            self.w.refresh()
            self.w.say(
                f"“{src['name']}” is now private." if audience == "private"
                else f"Agents can now retrieve excerpts from “{src['name']}”.",
                tone="accent",
            )
            self.tree.setFocus()

    def delete_source(self):
        src = self.selected()
        if not src:
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Delete source")
        box.setText(f"Delete “{src['name']}”?")
        box.setInformativeText(
            "Its excerpts are erased from this workspace, its citations stop resolving, and drafts that cite it "
            "become stale. Importing the same file again later needs your confirmation."
        )
        confirm = box.addButton("Delete source", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() != confirm:
            return
        ok, _ = self.w.attempt(lambda: self.w.call("delete", source=src["id"]))
        if ok:
            self.w.refresh()
            self.w.memory.rerun()
            self.w.say(f"Deleted “{src['name']}”.")


class RunDetail(QWidget):
    """One draft: exact content, its fingerprint, and explicit approval."""

    def __init__(self, window):
        super().__init__()
        self.w = window
        self.rid = None
        self.data = None
        self.editing = False
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._tick)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack)
        self.empty = EmptyState(
            "Nothing selected",
            "Choose a draft to read it, or prepare one from a search or a recurring opportunity.",
            mira=0,
        )
        self.stack.addWidget(self.empty)

        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(0, 0, 8, 0)
        v.setSpacing(10)
        v.addWidget(section("Draft"))
        self.title = heading("", 2)
        v.addWidget(self.title)
        chips = QHBoxLayout()
        chips.setSpacing(6)
        self.state_chip = chip()
        self.clock = chip("", "warn")
        chips.addWidget(self.state_chip)
        chips.addWidget(self.clock)
        chips.addStretch(1)
        v.addLayout(chips)
        self.explain = text_label("", "Body", 0.96)
        v.addWidget(self.explain)
        self.target = clip(text_label("", "Path", 0.9, selectable=True))
        self.target.setFont(mono())
        self.target.setAccessibleName("Target")
        v.addWidget(self.target)

        self.cites_label = section("Cited excerpts")
        v.addWidget(self.cites_label)
        self.cites_holder = QWidget()
        self.cites = FlowLayout(self.cites_holder)
        v.addWidget(self.cites_holder)

        self.editor = QPlainTextEdit()
        self.editor.setReadOnly(True)
        self.editor.setAccessibleName("Draft content")
        self.editor.setMinimumHeight(220)
        self.editor.setTabChangesFocus(True)
        self.editor.setFont(font(1.0))
        v.addWidget(self.editor, 1)
        shortcut("Esc", self.editor, self.discard_edit)

        edits = QHBoxLayout()
        self.edit_btn = button("Edit draft", None, self.start_edit)
        self.save_edit = button("Save revised version", "primary", self.save_revision)
        self.discard = button("Discard edits", "quiet", self.discard_edit, tip=f"Discard edits ({keys('Esc')})")
        edits.addWidget(self.edit_btn)
        edits.addWidget(self.save_edit)
        edits.addWidget(self.discard)
        edits.addStretch(1)
        v.addLayout(edits)

        self.approval = card("Approval")
        av = QVBoxLayout(self.approval)
        av.setContentsMargins(18, 14, 18, 14)
        av.setSpacing(8)
        self.read_check = QCheckBox("I have read this exact version")
        self.read_check.setAccessibleName("Confirm you have read this exact version")
        self.read_check.toggled.connect(self._armed)
        av.addWidget(self.read_check)
        self.fingerprint = text_label("", "Meta", 0.86, selectable=True)
        self.fingerprint.setFont(mono())
        av.addWidget(self.fingerprint)
        arow = QHBoxLayout()
        self.approve = button("Approve", "approve", self.approve_run)
        self.cancel = button("Cancel draft", "danger", self.cancel_run)
        arow.addWidget(self.approve)
        arow.addStretch(1)
        arow.addWidget(self.cancel)
        av.addLayout(arow)
        v.addWidget(self.approval)

        after = QHBoxLayout()
        self.withdraw = button("Preview withdrawal…", None, lambda: self.preview_withdrawal("withdraw"),
                               tip="Prepare a withdrawal you approve separately")
        self.withdraw_remote = button("Check remote withdrawal…", None,
                                      lambda: self.preview_withdrawal("withdraw_remote"))
        self.reconcile = button("Check again", None, self.check_again)
        self.reveal = button("Show exports folder", "quiet", self.show_exports)
        for b in (self.withdraw, self.withdraw_remote, self.reconcile, self.reveal):
            after.addWidget(b)
        after.addStretch(1)
        v.addLayout(after)
        v.addStretch(0)
        self.stack.addWidget(scrolled(body, clear=True))

    # -- display

    def clear(self):
        self.rid = None
        self.data = None
        self.editing = False
        self.timer.stop()
        self.stack.setCurrentIndex(0)

    def show_run(self, rid, quiet=False):
        ok, data = self.w.attempt(lambda: self.w.call("show", run=rid), quiet=quiet)
        if not ok:
            self.clear()
            return
        self.rid, self.data, self.editing = rid, data, False
        state = data["state"]
        op = data.get("operation")
        has_plan = "content" in data
        title, approve_text, verb = OPS.get(op, ("Draft", "Approve", ""))
        self.title.setText(title if op else "Draft")
        self.title.setAccessibleName(self.title.text())
        label, tone = STATES.get(state, (state.capitalize(), "muted"))
        set_chip(self.state_chip, label, tone)
        live = has_plan and state in ("ready", "approved")
        if live and state == "ready":
            deadline = when(data.get("expires", 0))
            if op in ("withdraw_file", "delete_webdav"):
                lead = data.get("content", "") + " " if op == "withdraw_file" else ""
                self.explain.setText(
                    f"{lead}This withdrawal expires at {deadline} and happens only if you approve this exact version."
                )
            else:
                self.explain.setText(
                    f"This is a probation draft. It expires at {deadline}, and nothing is written "
                    "unless you approve this exact version."
                )
        else:
            self.explain.setText(EXPLAIN.get(state, ""))
        if has_plan and op == "withdraw_file":
            self.target.setText(f"Will move {data.get('source', '')}\nto {data.get('target', '')}")
        elif has_plan and op:
            self.target.setText(f"{verb} {data.get('target', '')}")
        self.target.setToolTip(self.target.text())
        self.target.setVisible(has_plan and bool(op))

        clear_layout(self.cites)
        citations = data.get("citations") or []
        for number, citation in enumerate(citations[:24], 1):
            b = button(f"Excerpt {number}", "chip", accessible=f"Open cited excerpt {number}, citation {citation}",
                       tip=citation)
            b.clicked.connect(lambda _=False, c=citation, n=number: EvidenceDialog(
                self.w, [c], f"Cited excerpt {n}").exec())
            self.cites.addWidget(b)
        self.cites_label.setVisible(bool(citations))
        self.cites_holder.setVisible(bool(citations))

        editable_op = op in ("create_file", "publish_webdav")
        self.editor.setVisible(live and editable_op)
        self.editor.setPlainText(data.get("content", "") if editable_op else "")
        self._set_readonly(True)
        self.edit_btn.setVisible(live and editable_op and state == "ready")
        self.save_edit.setVisible(False)
        self.discard.setVisible(False)

        self.approval.setVisible(live)
        self.read_check.blockSignals(True)
        self.read_check.setChecked(False)
        self.read_check.blockSignals(False)
        digest = data.get("digest", "")
        self.fingerprint.setText(f"Version fingerprint {short_digest(digest)}")
        self.fingerprint.setToolTip(digest)
        self.fingerprint.setAccessibleName(f"Version fingerprint {digest}")
        self.approve.setText(approve_text)
        self.approve.setAccessibleName(approve_text)
        self.cancel.setVisible(state == "ready")
        self._armed(False)

        self.withdraw.setVisible(bool(data.get("withdrawable")))
        self.withdraw_remote.setVisible(bool(data.get("remote_receipt")) and state == "applied")
        self.reconcile.setVisible(state in ("approved", "dispatching", "uncertain"))
        exports = self.w.store.directory / "exports"
        self.reveal.setVisible(state in ("applied", "withdrawn") and exports.is_dir())

        self.timer.stop()
        if live and state == "ready":
            self.timer.start()
        self._tick()
        self.stack.setCurrentIndex(1)

    def _set_readonly(self, readonly):
        self.editor.setReadOnly(readonly)
        restyle(self.editor)

    def _armed(self, _checked=None):
        if not self.data:
            return
        remaining = self.data.get("expires", 0) - time.time()
        ok = (
            self.read_check.isChecked()
            and not self.editing
            and self.data.get("state") in ("ready", "approved")
            and (remaining > 0 or self.data.get("state") == "approved")
            and not self.w.busy_with("approve")
        )
        self.approve.setEnabled(ok)
        self.read_check.setEnabled(not self.editing)
        restyle(self.approval, armed="true" if ok else "false")

    def _tick(self):
        if not self.data or self.data.get("state") != "ready" or "content" not in self.data:
            self.clock.setVisible(False)
            return
        remaining = int(self.data.get("expires", 0) - time.time())
        self.clock.setVisible(True)
        if remaining <= 0:
            set_chip(self.clock, "Probation ended", "muted")
            self.timer.stop()
            self._armed()
            QTimer.singleShot(400, self.w.refresh)
        else:
            text = f"On probation · {remaining // 60}:{remaining % 60:02d} left"
            self.clock.setText(text)
            # Announce only at whole minutes to avoid chattering at screen readers.
            if remaining % 60 == 0 or not self.clock.accessibleName():
                self.clock.setAccessibleName(f"On probation, {max(1, remaining // 60)} minutes left")
            tone = "danger" if remaining < 60 else "warn"
            if self.clock.property("tone") != tone:
                restyle(self.clock, tone=tone)
            self._armed()

    # -- actions

    def start_edit(self):
        self.editing = True
        self._set_readonly(False)
        self.read_check.setChecked(False)
        self.edit_btn.setVisible(False)
        self.save_edit.setVisible(True)
        self.discard.setVisible(True)
        self._armed()
        self.editor.setFocus()
        self.w.say("Editing. Saving creates a new version that you approve separately.")

    def discard_edit(self):
        if not self.editing or not self.data:
            return
        self.show_run(self.rid)
        self.edit_btn.setFocus()
        self.w.say("Edits discarded.")

    def save_revision(self):
        if not self.data:
            return
        content = self.editor.toPlainText()
        ok, result = self.w.attempt(
            lambda: self.w.call("edit_preview", run=self.rid, digest=self.data["digest"], content=content)
        )
        if ok:
            self.w.refresh()
            self.show_run(self.rid)
            self.w.say(f"Saved a revised version ({short_digest(result['digest'])}). Read it, then approve.",
                       tone="accent")
            self.read_check.setFocus()

    def approve_run(self):
        if not self.data or not self.read_check.isChecked():
            return
        rid, digest = self.rid, self.data["digest"]
        self.approve.setEnabled(False)

        def done(result):
            self.w.refresh()
            self.show_run(rid)
            state = result.get("state")
            if state == "applied":
                where = result.get("target")
                self.w.say("Done." + (f" Written to {where}." if where else ""), tone="accent")
            else:
                self.w.say(EXPLAIN.get(state, f"Draft is now {state}."), tone="danger")

        def failed(message):
            self.w.say(explain(message), tone="danger")
            self.w.refresh()
            self.show_run(rid, quiet=True)

        self.w.run_job("approve", lambda store, _p: action(store, {"op": "approve", "run": rid, "digest": digest}),
                       done, failed)

    def cancel_run(self):
        if not self.rid:
            return
        rid = self.rid
        ok, _ = self.w.attempt(lambda: self.w.call("cancel", run=rid))
        if ok:
            self.w.refresh()
            self.show_run(rid)
            self.w.say("Draft canceled. Nothing was written.")

    def preview_withdrawal(self, op):
        rid = self.rid

        def done(result):
            self.w.refresh()
            self.w.open_run(result["id"])
            self.w.say("Withdrawal prepared. Read it, then approve it to proceed.")

        self.w.run_job("withdraw", lambda store, _p: action(store, {"op": op, "run": rid}), done)

    def check_again(self):
        rid = self.rid

        def done(_result):
            self.w.refresh()
            self.show_run(rid)
            self.w.say("Checked unfinished actions.")

        self.w.run_job("recover", lambda store, _p: workflows.recover(store), done)

    def show_exports(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.w.store.directory / "exports")))


class ReviewPage(Page):
    def __init__(self, window):
        super().__init__(
            window,
            "Automations",
            "Routines Taset noticed in your work, and drafts waiting for you. Nothing runs or is written until you "
            "approve the exact version you read.",
        )
        split = Split(900, (4, 6))
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(8)
        lv.addWidget(section("Recurring opportunities"))
        opp = QWidget()
        self.opps = QVBoxLayout(opp)
        self.opps.setContentsMargins(0, 0, 6, 0)
        self.opps.setSpacing(10)
        self.opps.addStretch(1)
        self.opps_area = scrolled(opp)
        lv.addWidget(self.opps_area, 3)
        lv.addSpacing(6)
        lv.addWidget(section("Drafts"))
        self.runs = card_list("Drafts")
        self.runs.currentItemChanged.connect(self._select)
        lv.addWidget(self.runs, 2)
        self.no_runs = text_label("No drafts yet. Prepare one from Search, a chat, or an opportunity above.", "Muted", 0.95)
        lv.addWidget(self.no_runs)
        split.addWidget(left)

        right = card()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(24, 20, 20, 18)
        self.detail = RunDetail(window)
        rv.addWidget(self.detail)
        split.addWidget(right)
        split.setSizes([380, 620])
        self.outer.addWidget(split, 1)
        self.signature = None

    def update_state(self, state):
        suggestions = state.get("suggestions", [])
        signature = [(s["family"], s["observed_days"], s["distinct_sources"]) for s in suggestions]
        if signature != self.signature or state.get("learning") != getattr(self, "_learning", None):
            self.signature = signature
            self._learning = state.get("learning")
            self._build_opportunities(suggestions, state)

        current = self.runs.currentItem()
        current_id = current.data(KEY) if current else self.detail.rid
        self.runs.blockSignals(True)
        self.runs.clear()
        restore = None
        for run in state.get("runs", []):
            label, tone = STATES.get(run["state"], (run["state"], "muted"))
            meta = label
            if run["state"] == "ready":
                left = int(run["expires"] - time.time())
                if left > 0:
                    meta += f" · {left // 60 + 1} min left"
            item = card_item(f"Draft · {when(run['created'])}",
                             f"Version {short_digest(run.get('digest') or '')}", meta, tone, run["id"])
            self.runs.addItem(item)
            if run["id"] == current_id:
                restore = item
        self.runs.blockSignals(False)
        has = bool(state.get("runs"))
        self.runs.setVisible(has)
        self.no_runs.setVisible(not has)
        if restore is not None:
            self.runs.setCurrentItem(restore)
            if not self.detail.editing and self.detail.data and self.detail.data.get("state") != next(
                (r["state"] for r in state["runs"] if r["id"] == current_id), None
            ):
                self.detail.show_run(current_id, quiet=True)
        elif self.detail.rid and not any(r["id"] == self.detail.rid for r in state.get("runs", [])):
            self.detail.clear()

    def _ask_agent(self):
        from . import acp
        self.w.go("chat")
        self.w.chat.new_chat()
        self.w.chat.send(dict(acp.STARTERS)["Automate my work"])

    def _build_opportunities(self, suggestions, state):
        clear_layout(self.opps)
        if not suggestions:
            if state.get("learning") != "on":
                text = ("Pattern detection is off, so I'm not noticing recurring lookups or repeated requests. "
                        "Turn it on in Settings if you'd like suggestions.")
            else:
                text = ("Nothing recurring yet. I suggest a routine only after I've seen the same lookup or "
                        "request on at least three separate days.")
            holder = QWidget()
            box = QVBoxLayout(holder)
            box.setContentsMargins(0, 0, 0, 0)
            box.addWidget(text_label(text, "Muted", 0.95))
            row = QHBoxLayout()
            if state.get("learning") != "on":
                row.addWidget(button("Open Settings", "quiet", lambda: self.w.go("controls")))
            row.addWidget(button("Ask an agent for ideas", "quiet", self._ask_agent,
                                 tip="An agent reads your shared memory and proposes automations with evidence. "
                                     "It cannot run them."))
            row.addStretch(1)
            box.addLayout(row)
            how = card()
            hv = QVBoxLayout(how)
            hv.setContentsMargins(16, 12, 16, 12)
            hv.setSpacing(4)
            hv.addWidget(heading("How recommendations stay useful and safe", 3))
            for line in ("Shown only when the same work repeats on at least 3 different days.",
                         "The evidence is checked again each time; deleted or edited sources stop counting.",
                         "Nothing new in 45 days hides it. Dismissing it twice hides it for good.",
                         "Each one says what it would read, write and send, and its risk.",
                         "Nothing runs until you approve the exact draft. Agents can draft, never approve."):
                hv.addWidget(text_label("· " + line, "Body", 0.9))
            box.addSpacing(8)
            box.addWidget(how)
            self.opps.addWidget(holder)
        for s in suggestions:
            self.opps.addWidget(self._opportunity(s))
        self.opps.addStretch(1)

    def _opportunity(self, s):
        box = card()
        v = QVBoxLayout(box)
        v.setContentsMargins(18, 16, 18, 14)
        v.setSpacing(6)
        kind, stages = s.get("kind"), s.get("stages") or []
        if kind == "repeated_requests" and len(stages) == 2:
            title = f"{stages[0].capitalize()}, then {stages[1]}"
        elif kind == "repeated_app_sequence" and len(stages) == 2:
            title = "Routine: " + " → ".join(stage.split(" · ")[0] for stage in stages)
        elif kind == "observed_screen_transitions" and stages:
            title = "Screen routine: " + stages[0].split(" ")[0]
        else:
            title = f"Repeated search: “{s['query']}”"
        v.addWidget(heading(title, 3))
        v.addWidget(text_label(s["proposal"], "Body", 0.95))
        v.addWidget(text_label(
            f"Seen on {s['observed_days']} different days. Open a day to see the evidence.", "Meta", 0.88))
        holder = QWidget()
        flow = FlowLayout(holder)
        shown_obs = s.get("observations", [])
        for obs in shown_obs[:6]:
            cites = [obs["citation"]] + ([obs["next_citation"]] if obs.get("next_citation") else [])
            label = day_label(obs["day"])
            b = button(label, "chip", accessible=f"Open evidence observed on {label}", tip="Open the evidence")
            b.clicked.connect(lambda _=False, c=cites, d=label: EvidenceDialog(self.w, c, f"Observed {d}").exec())
            flow.addWidget(b)
        if len(shown_obs) > 6:
            flow.addWidget(text_label(f"+{len(shown_obs) - 6} more days", "Meta", 0.85))
        v.addWidget(holder)
        strength = (s.get("review") or {}).get("strength")
        if strength:
            v.addWidget(text_label("Strong pattern" if strength == "strong" else "Emerging pattern", "Meta", 0.85))
        row = QHBoxLayout()
        prep = button("Prepare draft once", "primary", accessible=f"Prepare draft once for {title}")
        prep.clicked.connect(lambda _=False, b=prep: self.w.prepare_draft(
            s["query"], self.w.memory.destination_value(), s["family"], b))
        dismiss = button("Dismiss for 30 days", "quiet", accessible=f"Dismiss {title} for 30 days")
        dismiss.clicked.connect(lambda _=False: self.w.dismiss(s["family"]))
        row.addWidget(prep)
        row.addWidget(dismiss)
        row.addStretch(1)
        v.addLayout(row)
        box.setAccessibleName(title)
        return box

    def _select(self, current, _previous):
        if current is None:
            return
        if self.detail.editing and current.data(KEY) != self.detail.rid:
            answer = QMessageBox.question(self, "Discard edits?", "Leave this draft and discard your edits?")
            if answer != QMessageBox.StandardButton.Yes:
                self.runs.blockSignals(True)
                for i in range(self.runs.count()):
                    if self.runs.item(i).data(KEY) == self.detail.rid:
                        self.runs.setCurrentRow(i)
                self.runs.blockSignals(False)
                return
        self.detail.show_run(current.data(KEY))

    def select_run(self, rid):
        for i in range(self.runs.count()):
            if self.runs.item(i).data(KEY) == rid:
                self.runs.blockSignals(True)
                self.runs.setCurrentRow(i)
                self.runs.blockSignals(False)
                break
        self.detail.show_run(rid)


class ControlsPage(Page):
    def __init__(self, window):
        super().__init__(
            window,
            "Settings",
            "What Taset records, what Mira may notice, and what agents may read. Each change applies at once.",
        )
        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(0, 0, 6, 0)
        v.setSpacing(12)

        from .desktop_recording import RecordingCard

        v.addWidget(section("Recording"))
        self.recording = RecordingCard(window, self._row)
        window.recording_card = self.recording
        v.addWidget(self.recording)
        v.addSpacing(6)
        from .desktop_agent_work import AgentWorkCard

        v.addWidget(section("Agent work"))
        self.agent_work = AgentWorkCard(window, self._row)
        v.addWidget(self.agent_work)
        v.addSpacing(6)
        v.addWidget(section("Learning"))
        prefs = card()
        pv = QVBoxLayout(prefs)
        pv.setContentsMargins(22, 8, 22, 8)
        pv.setSpacing(0)
        self.learning = Switch("Pattern detection")
        self.learning.clicked.connect(lambda on: self.w.set_setting("learning", "on" if on else "off"))
        self.notices = Switch("Occasional suggestions")
        self.notices.clicked.connect(lambda on: self.w.set_setting("notices", "on" if on else "off"))
        self.imports = Switch("Imports")
        self.imports.clicked.connect(lambda on: self.w.set_setting("imports", "on" if on else "off"))
        rows = [
            ("Pattern detection (on this Mac only)",
             "Notice searches you repeat and requests repeated across imported agent sessions, so I can suggest "
             "routines. Observations stay encrypted in this workspace.", self.learning),
            ("Occasional suggestions",
             "Let me raise a recurring opportunity while this window is open, at most once a week.", self.notices),
            ("Imports",
             "When paused, nothing new can be imported or noted. Search and review keep working.", self.imports),
        ]
        for number, (title, text, switch) in enumerate(rows):
            if number:
                pv.addWidget(divider())
            switch.setAccessibleDescription(text)
            pv.addWidget(self._row(title, text, switch))
        v.addWidget(prefs)

        forget = card()
        fv = QVBoxLayout(forget)
        fv.setContentsMargins(22, 8, 22, 8)
        self.forget = button("Forget lookup history…", "danger", self.forget_history)
        fv.addWidget(self._row(
            "Forget lookup history",
            "Turns quiet learning off and erases observed lookups, session patterns, dismissals, and "
            "suggestion history. Your sources are kept.", self.forget))
        v.addWidget(forget)

        agents = card()
        av = QVBoxLayout(agents)
        av.setContentsMargins(22, 8, 22, 8)
        self.inspect = button("Inspect connections…", None, self.inspect_connections,
                              tip="Check Claude Code and Codex, the memory server and sharing. Changes nothing.")
        av.addWidget(self._row(
            "Agent connections",
            "See whether Claude Code and Codex are installed, whether they can reach this workspace right now, "
            "and how many sources they may read.", self.inspect))
        self.trust = button("Open report…", None, self.open_trust,
                            tip="Where data is stored, what agents may read and did read, and any organization policy.")
        self.signals = button("Share usage signals…", None, self.share_signals,
                              tip="Counts and outcomes only, for the Taset team. You see the exact file first.")
        av.addWidget(self._row(
            "Help improve Taset",
            "Save a file of counts and outcomes (readings per day, recommendations shown or dismissed, how chats "
            "went). It never contains text, titles, addresses, searches or citations. You decide whether to send it.",
            self.signals))
        av.addWidget(self._row(
            "Privacy and access",
            "A report you can share with IT: storage and encryption, sharing, the agent activity log, "
            "network use and your organization's policy.", self.trust))
        v.addWidget(agents)

        v.addSpacing(6)
        from .desktop_storage import StorageCard

        v.addWidget(section("Storage"))
        self.storage = StorageCard(window, self._row)
        v.addWidget(self.storage)
        v.addSpacing(6)
        v.addWidget(section("Workspace"))
        info = card()
        iv = QVBoxLayout(info)
        iv.setContentsMargins(22, 16, 22, 16)
        iv.setSpacing(8)
        self.ws_name = heading("", 3)
        iv.addWidget(self.ws_name)
        prow = QHBoxLayout()
        self.ws_path = clip(text_label("", "Path", 0.88, selectable=True, wrap=False))
        self.ws_path.setFont(mono())
        self.ws_path.setAccessibleName("Workspace folder")
        prow.addWidget(self.ws_path, 1)
        prow.addWidget(button("Reveal folder", "quiet", self.reveal))
        iv.addLayout(prow)
        self.ws_dest = text_label("", "Meta", 0.9)
        iv.addWidget(self.ws_dest)
        v.addWidget(info)
        v.addStretch(1)
        self.outer.addWidget(scrolled(body), 1)

    def share_signals(self):
        from . import signals
        from PySide6.QtWidgets import QFileDialog, QPlainTextEdit

        ok, shown = self.w.attempt(lambda: signals.preview(self.w.store, 14))
        if not ok:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Usage signals")
        dialog.resize(640, 620)
        v = QVBoxLayout(dialog)
        v.addWidget(heading("This is the whole file", 2))
        v.addWidget(text_label("Counts and outcomes from the last 14 days. No text, titles, addresses, searches, "
                               "citations or names. Saving does not send it; you choose whether to share the file.",
                               "Body"))
        view = QPlainTextEdit(json.dumps(shown["body"], indent=2, sort_keys=True))
        view.setReadOnly(True)
        view.setFont(mono())
        v.addWidget(view, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("Cancel", "quiet", dialog.reject))

        def save():
            path, _ = QFileDialog.getSaveFileName(dialog, "Save usage signals", "taset-signals.json", "JSON (*.json)")
            if not path:
                return
            done, result = self.w.attempt(lambda: signals.export(self.w.store, 14, shown["digest"], path))
            if done:
                self.w.say(f"Saved usage signals to {result['path']}.")
                dialog.accept()
        row.addWidget(button("Save file…", "primary", save))
        v.addLayout(row)
        dialog.exec()

    def open_trust(self):
        from .desktop_trust import TrustDialog

        self.w.trust_dialog = TrustDialog(self.w)
        self.w.trust_dialog.exec()

    def inspect_connections(self):
        opener = getattr(self.w, "inspect_connections", None)
        if opener:
            opener()
        else:
            self.w.say("Agent connections are available in the desktop app.")

    def _row(self, title, text, control):
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 12, 0, 12)
        h.setSpacing(18)
        col = QVBoxLayout()
        col.setSpacing(3)
        col.addWidget(heading(title, 3))
        row.body = text_label(text, "Body", 0.94)
        row.body.setVisible(bool(text))
        col.addWidget(row.body)
        h.addLayout(col, 1)
        h.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    def update_state(self, state):
        for switch, value in ((self.learning, state.get("learning") == "on"),
                              (self.notices, state.get("notices") == "on"),
                              (self.imports, state.get("capture", "on") == "on")):
            switch.blockSignals(True)
            switch.setChecked(value)
            switch.blockSignals(False)
            switch.update()
        self.storage.refresh()
        self.ws_name.setText(f"Workspace “{state.get('workspace', self.w.workspace)}”")
        self.ws_path.setText(str(self.w.store.directory))
        self.ws_path.setToolTip(str(self.w.store.directory))
        dest = state.get("destination")
        self.ws_dest.setText(
            f"Briefs can be created in local exports or published to {dest} after approval." if dest
            else "Briefs are created in this workspace's exports folder after approval. No external destination "
                 "is configured."
        )

    def forget_history(self):
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Forget lookup history")
        box.setText("Forget everything Mira observed about your habits?")
        box.setInformativeText("Pattern detection turns off. Observed lookups, session patterns, dismissals and "
                               "suggestion history are erased. Sources and drafts are kept.")
        confirm = box.addButton("Forget history", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() == confirm:
            self.w.set_setting("learning", "forget")

    def reveal(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.w.store.directory)))


# ---------------------------------------------------------------- window


class Window(QMainWindow):
    PAGES = ("today", "chat", "timeline", "memory", "sources", "review", "connections", "controls")
    LABELS = {"today": "Today", "chat": "Chat", "timeline": "Timeline", "memory": "Search", "sources": "Sources",
              "review": "Automations", "connections": "Connections", "controls": "Settings"}

    def __init__(self, home, workspace, store: Store):
        super().__init__()
        self.home, self.workspace, self.store = home, workspace, store
        self.state = {"sources": [], "runs": [], "suggestions": [], "capture": "on", "learning": "off",
                      "notices": "off", "destination": "", "workspace": workspace}
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)  # one writer at a time; jobs queue in order
        self.signals = JobSignals(self)
        self.signals.done.connect(self._job_done)
        self.signals.failed.connect(self._job_failed)
        self.signals.progress.connect(self._job_progress)
        self.jobs: dict[int, tuple] = {}
        # Page reads (Today, Timeline) take seconds on a large memory, so they run off the window's thread,
        # in their own pool so they never wait behind a write job.
        self.read_pool = QThreadPool(self)
        self.read_pool.setMaxThreadCount(2)
        self.read_signals = ReadSignals(self)
        self.read_signals.done.connect(self._read_done)
        self.read_signals.failed.connect(self._read_failed)
        self._reads: dict = {}
        self._next_job = 0
        self.notice_family = None

        self.setWindowTitle(f"Taset Neo · {workspace}")
        self.setWindowIcon(MiraSprite.icon())
        self.setMinimumSize(760, 560)
        self.setAcceptDrops(True)
        self._build()
        self._menus()
        settings = QSettings("Taset", "Taset Neo")
        if not self.restoreGeometry(settings.value("geometry", b"") or b""):
            self.resize(1180, 780)
        self.refresh()
        self.load_recents()
        self.notice_timer = QTimer(self)
        self.notice_timer.setInterval(60_000)
        self.notice_timer.timeout.connect(self.check_notice)
        self.notice_timer.start()
        QTimer.singleShot(1500, self.check_notice)

    # -- layout

    def _build(self):
        root = QWidget()
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)

        self.sidebar = QFrame()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setFixedWidth(236)
        sv = QVBoxLayout(self.sidebar)
        sv.setContentsMargins(14, 22, 14, 16)
        sv.setSpacing(4)
        brand = QHBoxLayout()
        brand.setSpacing(10)
        self.mira = MiraView(56)
        brand.addWidget(self.mira, 0, Qt.AlignmentFlag.AlignVCenter)
        names = QVBoxLayout()
        names.setSpacing(0)
        title = QLabel("Taset Neo")
        title.setObjectName("Brand")
        title.setFont(font(1.3, QFont.Weight.Medium, display_family()))
        names.addWidget(title)
        ws = QLabel(self.workspace)
        ws.setObjectName("Workspace")
        ws.setFont(font(0.88))
        ws.setAccessibleName(f"Workspace {self.workspace}")
        names.addWidget(ws)
        brand.addLayout(names, 1)
        sv.addLayout(brand)
        self.mood = text_label("", "Mood", 0.88)
        self.mood.setContentsMargins(4, 8, 4, 10)
        self.mood.setAccessibleName("Mira's status")
        sv.addWidget(self.mood)

        self.nav = Nav([self.LABELS[name] for name in self.PAGES])
        self.nav.setObjectName("Nav")
        self.nav.setAccessibleName("Sections")
        for number, name in enumerate(self.PAGES, 1):
            self.nav.button(number - 1).setToolTip(f"{self.LABELS[name]} ({keys(f'Ctrl+{number}')})")
        self.nav.setFont(font(1.0))
        sv.addWidget(self.nav)
        sv.addSpacing(10)
        recents_head = QHBoxLayout()
        recents_head.addWidget(section("Recent chats"))
        recents_head.addStretch(1)
        sv.addLayout(recents_head)
        self.recents = QListWidget()
        self.recents.setObjectName("Recents")
        self.recents.setAccessibleName("Recent chats")
        self.recents.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.recents.setFont(font(0.9))
        self.recents.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.recents.itemActivated.connect(self._open_recent)
        self.recents.itemClicked.connect(self._open_recent)
        sv.addWidget(self.recents, 1)
        self.side_chips = QVBoxLayout()
        self.side_chips.setSpacing(6)
        from .desktop_recording import sidebar_chip

        self.recorder = None
        self.recording_chip = sidebar_chip(self)
        self.side_chips.addWidget(self.recording_chip, 0, Qt.AlignmentFlag.AlignLeft)
        self.learning_chip = chip()
        self.imports_chip = chip()
        for c in (self.learning_chip, self.imports_chip):
            self.side_chips.addWidget(c, 0, Qt.AlignmentFlag.AlignLeft)
        sv.addLayout(self.side_chips)
        h.addWidget(self.sidebar)

        content = QWidget()
        cv = QVBoxLayout(content)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(0)
        self.banner = card("Banner")
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(16, 10, 10, 10)
        bl.setSpacing(10)
        self.banner_mira = MiraView(30, animate=False)
        self.banner_mira.set_mood("noticing")
        bl.addWidget(self.banner_mira)
        self.banner_text = text_label("", "Body")
        bl.addWidget(self.banner_text, 1)
        bl.addWidget(button("Review", "primary", self._notice_review))
        bl.addWidget(button("Snooze 30 days", "quiet", self._notice_snooze))
        bl.addWidget(button("Not now", "quiet", lambda: self._hide_banner(), accessible="Hide this suggestion"))
        self.banner.setVisible(False)
        holder = QWidget()
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(24, 14, 24, 0)
        hl.addWidget(self.banner)
        self.banner_holder = holder
        holder.setVisible(False)
        cv.addWidget(holder)

        self.pages = QStackedWidget()
        from .desktop_timeline import TimelinePage
        from .desktop_chat import ChatPage
        from .desktop_hub import ConnectionsPage
        from .desktop_today import TodayPage

        self.chat = ChatPage(self)
        self.chat.recents_changed.connect(self.load_recents)
        self.memory = MemoryPage(self)
        self.timeline = TimelinePage(self)
        self.sources = SourcesPage(self)
        self.review = ReviewPage(self)
        self.controls = ControlsPage(self)
        self.connections = ConnectionsPage(self)
        self.today = TodayPage(self)
        for name in self.PAGES:
            self.pages.addWidget(self.page(name))
        cv.addWidget(self.pages, 1)
        h.addWidget(content, 1)
        self.setCentralWidget(root)
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.nav.currentRowChanged.connect(lambda _: hasattr(self, "status") and self.status.setText(""))
        self.nav.currentRowChanged.connect(self._page_shown)
        self.nav.setCurrentRow(0)

        bar = self.statusBar()
        bar.setSizeGripEnabled(True)
        self.status = QLabel("")
        self.status.setObjectName("Status")
        self.status.setAccessibleName("Status")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setContentsMargins(12, 2, 12, 2)
        bar.addWidget(self.status, 1)
        self.spinner = QProgressBar()
        self.spinner.setRange(0, 0)
        self.spinner.setTextVisible(False)
        self.spinner.setFixedWidth(120)
        self.spinner.setAccessibleName("Working")
        self.spinner.setVisible(False)
        bar.addPermanentWidget(self.spinner)
        self.status_clear = QTimer(self)
        self.status_clear.setSingleShot(True)
        self.status_clear.timeout.connect(lambda: self.status.setText(""))

    def _menus(self):
        bar = self.menuBar()
        file = bar.addMenu("&File")
        self._action(file, "Import Files…", QKeySequence.StandardKey.Open, self.sources.choose_files)
        self._action(file, "New Chat", QKeySequence.StandardKey.New, self.new_chat)
        self._action(file, "New Note", QKeySequence("Ctrl+Shift+N"), self.sources.focus_note)
        file.addSeparator()
        quit_action = self._action(file, "Quit Taset Neo", QKeySequence.StandardKey.Quit, self.close)
        quit_action.setMenuRole(QAction.MenuRole.QuitRole)
        edit = bar.addMenu("&Edit")
        self._action(edit, "Find in Memory", QKeySequence.StandardKey.Find, self.find)
        go = bar.addMenu("&Go")
        for number, name in enumerate(self.PAGES, 1):
            self._action(go, self.LABELS[name], QKeySequence(f"Ctrl+{number}"), lambda n=name: self.go(n))
        go.addSeparator()
        self._action(go, "Today’s Timeline", QKeySequence("Ctrl+Shift+T"), self.show_today)
        self._action(go, "Previous Day", QKeySequence("Ctrl+["), lambda: self.timeline.step(-1))
        self._action(go, "Next Day", QKeySequence("Ctrl+]"), lambda: self.timeline.step(1))
        go.addSeparator()
        bindings = {}
        for seq in [*QKeySequence.keyBindings(QKeySequence.StandardKey.Refresh), QKeySequence("Ctrl+R")]:
            bindings.setdefault(seq.toString(), seq)
        self._action(go, "Refresh", list(bindings.values()), self._manual_refresh)
        help_menu = bar.addMenu("&Help")
        self._action(help_menu, "Get Started…", None, self.get_started)
        about = self._action(help_menu, "About Taset Neo", None, self.about)
        about.setMenuRole(QAction.MenuRole.AboutRole)

    def _action(self, menu, text, shortcut, slot):
        act = QAction(text, self)
        if isinstance(shortcut, QKeySequence.StandardKey):
            act.setShortcuts(QKeySequence.keyBindings(shortcut))
        elif isinstance(shortcut, list):
            act.setShortcuts(shortcut)
        elif shortcut is not None:
            act.setShortcut(shortcut)
        act.triggered.connect(lambda _=False: slot())
        menu.addAction(act)
        self.addAction(act)
        return act

    def resizeEvent(self, event):
        compact = event.size().width() < 940
        self.sidebar.setFixedWidth(196 if compact else 236)
        super().resizeEvent(event)

    # -- navigation & status

    def page(self, name):
        return {"controls": self.controls, "review": self.review, "memory": self.memory}.get(name) or getattr(self, name)

    def go(self, name):
        self.nav.setCurrentRow(self.PAGES.index(name))

    def get_started(self):
        from .desktop_setup import GetStarted
        self.recording_card.in_tour = True
        try:
            GetStarted(self).exec()
        finally:
            self.recording_card.in_tour = False

    def _page_shown(self, index):
        """Pages that look at this Mac (agents, permissions) refresh when they are opened."""
        page = self.pages.widget(index) if hasattr(self, "pages") else None
        shown = getattr(page, "on_show", None)
        if shown:
            shown()

    def new_chat(self):
        self.go("chat")
        self.chat.new_chat()

    def load_recents(self):
        from . import acp

        self.recents.clear()
        try:
            saved = acp.chats(self.store, 30)
        except Exception:
            saved = []
        for c in saved:
            item = QListWidgetItem(c["title"].splitlines()[0][:60] or "Chat")
            item.setData(Qt.ItemDataRole.UserRole, c["id"])
            item.setToolTip(f"{c['title'][:200]}\n{when(c['updated'])}")
            self.recents.addItem(item)
        if not saved:
            item = QListWidgetItem("No chats yet")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.recents.addItem(item)

    def _open_recent(self, item):
        chat_id = item.data(Qt.ItemDataRole.UserRole)
        if chat_id:
            self.go("chat")
            self.chat.show_saved(chat_id)

    def show_today(self):
        self.go("timeline")
        self.timeline.tabs.setCurrentIndex(self.timeline.TIMELINE)
        self.timeline.show_day(date.today().isoformat())

    def find(self):
        self.go("memory")
        self.memory.focus_search()

    def say(self, text, tone=""):
        self.status.setText(text)
        self.status.setAccessibleName(text)
        restyle(self.status, tone=tone)
        announce(self.status)
        self.status_clear.start(14_000 if tone != "danger" else 30_000)

    def about_text(self):
        from . import __version__
        return (f"Taset Neo {__version__}\n\n" + self.ABOUT)

    ABOUT = ("Taset Neo keeps a private, cited memory of the sources you choose, and prepares drafts that "
             "wait for your approval of the exact version.\n\nMira is your workspace apprentice.")

    def about(self):
        QMessageBox.about(self, "About Taset Neo", self.about_text())

    # -- data

    def call(self, op, **data):
        return action(self.store, {"op": op, **data})

    def attempt(self, fn, quiet=False):
        try:
            return True, fn()
        except Exception as exc:
            if not quiet:
                self.say(explain(exc), tone="danger")
            return False, exc

    def refresh(self):
        ok, state = self.attempt(lambda: self.call("state"))
        if not ok:
            return
        self.state = state
        for page in (self.memory, self.timeline, self.sources, self.review, self.controls, self.connections, self.today):
            page.update_state(state)
        self._chrome()

    def _manual_refresh(self):
        self.refresh()
        self.say("Up to date.")

    def _chrome(self):
        state = self.state
        waiting = len(state.get("suggestions", [])) + sum(1 for r in state.get("runs", []) if r["state"] == "ready")
        self.nav.button(self.PAGES.index("review")).set_badge(
            waiting, f"Automations, {waiting} waiting" if waiting else "Automations")
        learning = state.get("learning") == "on"
        set_chip(self.learning_chip, "Patterns on" if learning else "Patterns off",
                 "accent" if learning else "muted")
        self.learning_chip.setVisible(False)  # shown in Mira's line; the sidebar only flags what needs you
        paused = state.get("capture", "on") != "on"
        set_chip(self.imports_chip, "Imports paused" if paused else "Imports on", "warn" if paused else "muted")
        self.imports_chip.setVisible(paused)
        self._mood()

    def _mood(self):
        state = self.state
        waiting = len(state.get("suggestions", [])) + sum(1 for r in state.get("runs", []) if r["state"] == "ready")
        if self.jobs:
            text, mood = next(iter(self.jobs.values()))[3] or "Working…", "working"
        elif not state.get("sources"):
            text, mood = "Waiting for a first source.", "idle"
        elif waiting:
            text, mood = f"{waiting} waiting in Automations.", "noticing"
        elif state.get("learning") != "on":
            text, mood = "Ready. Pattern detection is off.", "idle"
        else:
            text, mood = "Ready, learning quietly.", "idle"
        self.mood.setText(text)
        self.mood.setAccessibleName(f"Mira: {text}")
        self.mira.set_mood(mood)

    def set_setting(self, name, value):
        op = {"learning": "learning", "notices": "notices", "imports": "imports"}[name]
        ok, _ = self.attempt(lambda: self.call(op, value=value))
        self.refresh()
        if ok:
            messages = {
                ("learning", "on"): "Pattern detection is on.",
                ("learning", "off"): "Pattern detection is off.",
                ("learning", "forget"): "Lookup history forgotten. Pattern detection is off.",
                ("notices", "on"): "Occasional suggestions are on.",
                ("notices", "off"): "Suggestions muted.",
                ("imports", "on"): "Imports resumed.",
                ("imports", "off"): "Imports paused.",
            }
            self.say(messages.get((name, value), "Updated."), tone="accent")

    def dismiss(self, family):
        ok, _ = self.attempt(lambda: self.call("dismiss", family=family))
        if ok:
            self.refresh()
            self.say("Dismissed for 30 days.")

    def prepare_draft(self, query, destination, family, trigger=None):
        if trigger is not None:
            trigger.setEnabled(False)

        def restore():
            if trigger is not None:
                try:
                    trigger.setEnabled(True)
                except RuntimeError:  # the button was rebuilt meanwhile
                    pass

        def done(result):
            restore()
            self.refresh()
            self.open_run(result["id"])
            self.say("Draft prepared. Read it, then approve the exact version or cancel it.", tone="accent")

        def failed(message):
            restore()
            self.say(explain(message), tone="danger")

        data = {"op": "preview", "query": query, "destination": destination, "family": family}
        self.run_job("Preparing a draft…", lambda store, _p: action(store, dict(data)), done, failed)

    def open_run(self, rid):
        self.go("review")
        self.review.select_run(rid)

    # -- background jobs

    def run_job(self, label, fn, done, failed=None, progress=None):
        self._next_job += 1
        ident = self._next_job
        text = {"approve": "Applying your approval…", "withdraw": "Preparing a withdrawal…",
                "recover": "Checking unfinished actions…"}.get(label, label)
        self.jobs[ident] = (done, failed, progress, text, label)
        self.pool.start(Job(ident, self.home, self.workspace, fn, self.signals))
        self.spinner.setVisible(True)
        self.say(text)
        self._mood()
        self.review.detail._armed()

    def background(self, key, fn, done, failed=None):
        """Run a read ``fn(store, progress)`` on a worker with its own Store, then ``done(result)`` here.

        One read per key at a time; a request made while one runs replaces any earlier waiting one, so a page
        shows the newest answer and never a stale one. Nothing here blocks the window.
        """
        slot = self._reads.get(key)
        if slot is not None:
            slot["next"] = (fn, done, failed)
            return
        self._reads[key] = {"next": None, "done": done, "failed": failed}
        self.read_pool.start(Job(key, self.home, self.workspace, fn, self.read_signals))

    @Slot(object, object)
    def _read_done(self, key, result):
        slot = self._reads.pop(key, None)
        if slot is None:
            return
        if slot["next"]:
            return self.background(key, *slot["next"])
        try:
            slot["done"](result)
        except Exception as exc:
            self.say(explain(exc), tone="danger")

    @Slot(object, str)
    def _read_failed(self, key, message):
        slot = self._reads.pop(key, None)
        if slot is None:
            return
        if slot["next"]:
            return self.background(key, *slot["next"])
        if slot["failed"]:
            slot["failed"](message)
        else:
            self.say(explain(message), tone="danger")

    def busy_with(self, label):
        return any(job[4] == label for job in self.jobs.values())

    @Slot(int, object)
    def _job_done(self, ident, result):
        job = self.jobs.pop(ident, None)
        self._job_finished()
        if job:
            try:
                job[0](result)
            except Exception as exc:
                self.say(explain(exc), tone="danger")

    @Slot(int, str)
    def _job_failed(self, ident, message):
        job = self.jobs.pop(ident, None)
        self._job_finished()
        if job and job[1]:
            job[1](message)
        else:
            self.say(explain(message), tone="danger")
            self.refresh()

    @Slot(int, str)
    def _job_progress(self, ident, text):
        job = self.jobs.get(ident)
        if job:
            self.jobs[ident] = (*job[:3], text, job[4])
            if job[2]:
                job[2](text)
            self._mood()

    def _job_finished(self):
        self.spinner.setVisible(bool(self.jobs))
        self._mood()
        self.review.detail._armed()

    # -- notices

    def check_notice(self):
        if self.jobs or not self.isActiveWindow() or self.state.get("notices") != "on":
            return
        ok, candidate = self.attempt(lambda: self.call("notice"), quiet=True)
        if not ok or not candidate:
            return
        self.notice_family = candidate["family"]
        self.banner_text.setText(candidate["proposal"])
        self.banner_text.setAccessibleName(f"Mira suggests: {candidate['proposal']}")
        self.banner.setVisible(True)
        self.banner_holder.setVisible(True)
        announce(self.banner_text)

    def _hide_banner(self):
        self.banner.setVisible(False)
        self.banner_holder.setVisible(False)

    def _notice_review(self):
        self._hide_banner()
        self.refresh()
        self.go("review")

    def _notice_snooze(self):
        if self.notice_family:
            self.dismiss(self.notice_family)
        self._hide_banner()

    # -- drag and drop

    def _paths(self, mime):
        if not mime.hasUrls():
            return []
        paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()]
        return [p for p in paths if p and Path(p).is_file()]

    def dragEnterEvent(self, event):
        if self._paths(event.mimeData()) and self.state.get("capture", "on") == "on":
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        paths = self._paths(event.mimeData())
        if paths:
            event.acceptProposedAction()
            self.sources.import_paths(paths)

    # -- lifecycle

    def keeps_running(self):
        """While recording is on, closing the window leaves Taset running in the menu bar."""
        from . import recorder
        from PySide6.QtWidgets import QSystemTrayIcon
        return (not getattr(self, "quitting", False) and self.recorder is not None
                and recorder.settings(self.store)["on"] and QSystemTrayIcon.isSystemTrayAvailable())

    # Set by main(): how the installed app ends its process once everything is saved (see leave()).
    final_exit = None

    def quit_app(self):
        """Quit for real: stop recording and close (the menu bar's Quit and ⌘Q come here)."""
        self.quitting = True
        self.close()

    def closeEvent(self, event):
        if self.keeps_running():
            QSettings("Taset", "Taset Neo").setValue("geometry", self.saveGeometry())
            self.hide()
            event.ignore()
            tray = getattr(getattr(self, "recording_card", None), "tray", None)
            if tray and not QSettings("Taset", "Taset Neo").value("told_keeps_running", False, bool):
                QSettings("Taset", "Taset Neo").setValue("told_keeps_running", True)
                tray.icon.showMessage("Taset keeps recording", "It runs in the menu bar while the window is "
                                      "closed. Choose Quit Taset Neo there to stop it.")
            return
        if self.jobs:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle("Work in progress")
            box.setText("Mira is still working.")
            box.setInformativeText("Quit when the current work finishes? The window closes right away.")
            wait = box.addButton("Finish and quit", QMessageBox.ButtonRole.AcceptRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(wait)
            box.exec()
            if box.clickedButton() != wait:
                event.ignore()
                return
            self.hide()
            self.pool.waitForDone()
        QSettings("Taset", "Taset Neo").setValue("geometry", self.saveGeometry())
        self.read_pool.waitForDone(5000)  # page reads are read-only; let them finish before files are closed
        self.notice_timer.stop()
        if self.recorder:
            self.recorder.stop(wait=3)
        if getattr(self, "trace_syncer", None):
            self.trace_syncer.stop(wait=3)
        self.chat.new_chat()
        try:
            self.store.db.close()
        finally:
            super().closeEvent(event)
            if self.final_exit:
                self.final_exit()
            else:
                QApplication.quit()


def leave():
    """End the process once the window has saved and closed everything.

    On macOS, QApplication.quit() ends in exit(), where PySide destroys its wrappers in an order that crashes, and
    macOS then tells the user the app "quit unexpectedly" on every Quit. Nothing is left to save at this point.
    """
    QSettings("Taset", "Taset Neo").sync()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    os._exit(0)


class _QuitWatcher(QObject):
    """⌘Q and the app menu's Quit send a Quit event before closing windows: mark it as a real quit."""

    def __init__(self, window):
        super().__init__(window)
        self.window = window

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Quit:
            self.window.quitting = True
        return False


# ---------------------------------------------------------------- entry point


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="taset-desktop", description="Taset Neo desktop workbench")
    parser.add_argument("--home", default=os.environ.get("TASET_HOME", str(Path.home() / ".taset-neo")))
    parser.add_argument("--workspace", default="personal")
    parser.add_argument("--smoke-screenshot", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--background", action="store_true",
                        help="start in the menu bar without opening the window (used when opening at login)")
    args, qt_args = parser.parse_known_args(sys.argv[1:] if argv is None else argv)
    os.umask(0o077)

    app = QApplication.instance()
    if app is None:
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
        app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName("Taset Neo")
    app.setApplicationDisplayName("Taset Neo")
    app.setOrganizationName("Taset")
    app.setStyle("Fusion")
    if sys.platform == "win32" and app.font().pointSizeF() < 10:
        f = app.font()
        f.setPointSizeF(10)
        app.setFont(f)
    apply_theme(app)
    app.setWindowIcon(MiraSprite.icon())

    try:
        store = Store(args.home, args.workspace)
    except Exception as exc:
        QMessageBox.critical(None, "Taset Neo", f"The workspace could not be opened.\n\n{explain(exc)}")
        return 2

    window = Window(args.home, args.workspace, store)
    hints = app.styleHints()
    if hasattr(hints, "colorSchemeChanged"):
        def rescheme(*_):
            apply_theme(app)
            MiraSprite._cache.clear()
            window.refresh()
            for widget in app.allWidgets():
                widget.update()

        hints.colorSchemeChanged.connect(rescheme)
    from .desktop_agents import install
    install(window, args.home, args.workspace)
    app.setQuitOnLastWindowClosed(False)  # the window decides: keep recording in the menu bar, or quit
    app.installEventFilter(_QuitWatcher(window))

    def reopen(state):
        if state == Qt.ApplicationState.ApplicationActive and not window.isVisible() and not args.smoke_screenshot:
            window.showNormal()  # clicking the Dock icon brings the window back
    app.applicationStateChanged.connect(reopen)
    from . import recorder
    recording = not args.smoke_screenshot and recorder.settings(store)["on"]
    if not (args.background and recording):
        window.show()
    if recording:
        from .desktop_recording import ensure_recorder
        ensure_recorder(window)
        window.recording_card.refresh()
    if not args.smoke_screenshot:
        window.final_exit = leave
        from .desktop_agent_work import ensure_syncer
        ensure_syncer(window)
        if store.rescrub_needed():  # once per change of the privacy rules, in the background
            window.run_job("Removing passwords and keys from older memory…", lambda st, _p: st.rescrub(),
                           lambda counts: window.say(
                               f"Privacy rules applied to older memory: {counts['excerpts_cleaned']} excerpts cleaned."))
    if not args.smoke_screenshot and not store.setting("get_started_seen"):
        with store.tx():
            store.setting_set("get_started_seen", "1")
        QTimer.singleShot(150, window.get_started)
    if args.smoke_screenshot:
        def capture_window():
            saved = window.grab().save(str(args.smoke_screenshot))
            window.close()
            app.exit(0 if saved else 1)
        QTimer.singleShot(350, capture_window)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
