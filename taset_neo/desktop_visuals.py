"""Drawn illustrations for first run and the permission guide, in the app's own ink.

No image files: everything is painted from the theme, so it follows light and dark mode and stays sharp.
See docs/design/NEO_UI.md.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget


def _ui():
    from . import desktop
    return desktop


def _c(name):
    return QColor(_ui().THEME[name])


class StepDots(QWidget):
    """Progress through a short flow: a dot per step joined by a hairline, the current step named."""

    def __init__(self, names):
        super().__init__()
        self.names, self.index = list(names), 0
        self.setFixedHeight(40)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_index(self, index):
        self.index = index
        self.setAccessibleName(f"Step {index + 1} of {len(self.names)}: {self.names[index]}")
        self.update()

    def paintEvent(self, _):
        d = _ui()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        f = d.font(0.84)
        fm = QFontMetrics(f)
        p.setFont(f)
        x, y = 6.0, 12.0
        gap = 26.0
        for i, name in enumerate(self.names):
            done, now = i < self.index, i == self.index
            if i:
                p.setPen(QPen(_c("accent_line" if i <= self.index else "line_strong"), 1.2))
                p.drawLine(QPointF(x - gap + 4, y), QPointF(x - 8, y))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_c("accent") if (done or now) else _c("line_strong"))
            p.drawEllipse(QPointF(x, y), 5 if now else 4, 5 if now else 4)
            p.setPen(_c("ink" if now else "muted"))
            if now:
                bold = QFont(f)
                bold.setWeight(QFont.Weight.DemiBold)
                p.setFont(bold)
            p.drawText(QPointF(x + 11, y + fm.ascent() / 2 - 1), name)
            p.setFont(f)
            x += 11 + fm.horizontalAdvance(name) + gap + 8


class Glyph(QWidget):
    """A small drawn mark in a soft circle: 'see' (an eye), 'never' (a crossed circle), 'local' (a house),
    'ask' (a speech mark), 'cite' (a page with a fold)."""

    def __init__(self, kind, size=34):
        super().__init__()
        self.kind = kind
        self.setFixedSize(size, size)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = self.width()
        warn = self.kind == "never"
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_c("warn_soft" if warn else "accent_soft"))
        p.drawEllipse(QRectF(0, 0, s, s))
        ink = _c("warn" if warn else "accent")
        p.setPen(QPen(ink, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        c = s / 2
        u = s / 34
        if self.kind == "see":
            path = QPainterPath()
            path.moveTo(c - 10 * u, c)
            path.quadTo(c, c - 9 * u, c + 10 * u, c)
            path.quadTo(c, c + 9 * u, c - 10 * u, c)
            p.drawPath(path)
            p.setBrush(ink)
            p.drawEllipse(QPointF(c, c), 2.6 * u, 2.6 * u)
        elif self.kind == "never":
            p.drawEllipse(QPointF(c, c), 8 * u, 8 * u)
            p.drawLine(QPointF(c - 5.6 * u, c + 5.6 * u), QPointF(c + 5.6 * u, c - 5.6 * u))
        elif self.kind == "local":
            path = QPainterPath()
            path.moveTo(c - 8 * u, c - 1 * u)
            path.lineTo(c, c - 8 * u)
            path.lineTo(c + 8 * u, c - 1 * u)
            p.drawPath(path)
            p.drawRect(QRectF(c - 6 * u, c - 1 * u, 12 * u, 9 * u))
        elif self.kind == "ask":
            path = QPainterPath()
            path.addRoundedRect(QRectF(c - 9 * u, c - 7 * u, 18 * u, 12 * u), 4 * u, 4 * u)
            p.drawPath(path)
            p.drawLine(QPointF(c - 4 * u, c + 5 * u), QPointF(c - 6 * u, c + 9 * u))
        else:  # cite
            path = QPainterPath()
            path.moveTo(c - 6 * u, c - 9 * u)
            path.lineTo(c + 3 * u, c - 9 * u)
            path.lineTo(c + 7 * u, c - 5 * u)
            path.lineTo(c + 7 * u, c + 9 * u)
            path.lineTo(c - 6 * u, c + 9 * u)
            path.closeSubpath()
            p.drawPath(path)
            for dy in (-1, 3):
                p.drawLine(QPointF(c - 3 * u, c + dy * u), QPointF(c + 4 * u, c + dy * u))


def point(kind, title, text):
    """A glyph beside a short title and one line of explanation."""
    d = _ui()
    row = QWidget()
    h = QHBoxLayout(row)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(14)
    h.addWidget(Glyph(kind), 0, Qt.AlignmentFlag.AlignTop)
    v = QVBoxLayout()
    v.setSpacing(2)
    v.addWidget(d.text_label(title, "H3", 1.0))
    v.addWidget(d.text_label(text, "Body", 0.93))
    h.addLayout(v, 1)
    return row


class SettingsMock(QWidget):
    """A drawing of the macOS privacy list with Taset's row and its switch, so people know what to look for.

    ``granted`` turns the drawn switch on; until then Taset's row is outlined in the accent colour."""

    def __init__(self, pane="Accessibility", holder="Taset Neo", icon: QPixmap | None = None):
        super().__init__()
        self.pane, self.holder, self.icon, self.granted = pane, holder, icon, False
        self.setMinimumSize(QSize(300, 168))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(f"Picture of System Settings, {pane}: the switch next to {holder}")

    def set_granted(self, on):
        self.granted = on
        self.update()

    def _switch(self, p, x, y, on):
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_c("accent") if on else _c("line_strong"))
        p.drawRoundedRect(QRectF(x, y, 30, 18), 9, 9)
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QPointF(x + (21 if on else 9), y + 9), 7, 7)

    def paintEvent(self, _):
        d = _ui()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(QPen(_c("line_strong"), 1))
        p.setBrush(_c("field"))
        p.drawRoundedRect(r, 10, 10)
        # window bar with the three lights, drawn in muted ink
        for i in range(3):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_c("line_strong"))
            p.drawEllipse(QPointF(r.left() + 14 + i * 13, r.top() + 14), 4, 4)
        p.setPen(_c("muted"))
        p.setFont(d.font(0.8))
        p.drawText(QRectF(r.left() + 58, r.top() + 4, r.width() - 66, 20),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   f"Privacy & Security  ›  {self.pane}")
        # list body
        body = QRectF(r.left() + 12, r.top() + 32, r.width() - 24, r.height() - 44)
        p.setPen(QPen(_c("line"), 1))
        p.setBrush(_c("surface"))
        p.drawRoundedRect(body, 8, 8)
        row_h = body.height() / 3
        rows = [("Another app", False, False), (self.holder, self.granted, True), ("Something else", True, False)]
        for i, (name, on, ours) in enumerate(rows):
            top = body.top() + i * row_h
            if i:
                p.setPen(QPen(_c("line"), 1))
                p.drawLine(QPointF(body.left() + 40, top), QPointF(body.right() - 10, top))
            row = QRectF(body.left() + 4, top + 3, body.width() - 8, row_h - 6)
            if ours and not self.granted:
                p.setPen(QPen(_c("accent"), 1.8))
                p.setBrush(_c("accent_soft"))
                p.drawRoundedRect(row, 7, 7)
            icon = QRectF(row.left() + 8, row.center().y() - 10, 20, 20)
            if ours and self.icon is not None and not self.icon.isNull():
                p.drawPixmap(icon.toRect(), self.icon)
            else:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(_c("chip"))
                p.drawRoundedRect(icon, 5, 5)
            f = d.font(0.88, QFont.Weight.DemiBold if ours else QFont.Weight.Normal)
            p.setFont(f)
            p.setPen(_c("ink" if ours else "muted"))
            p.drawText(QRectF(icon.right() + 10, row.top(), row.width() - 90, row.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, name)
            self._switch(p, row.right() - 42, row.center().y() - 9, on)


class AnswerDemo(QFrame):
    """An example of what Taset gives you: a question and an answer whose claims open their evidence."""

    QUESTION = "What did I promise the Acme team on Tuesday?"
    ANSWER = ("You said you'd send the revised pricing by Friday and loop in Priya on the SSO bug. "
              "Later that afternoon you drafted the pricing doc in Notion.")
    CITES = ("Zoom · Tue 14:02", "Slack · Tue 14:20", "Notion · Tue 16:45")

    def __init__(self):
        super().__init__()
        d = _ui()
        self.setObjectName("Card")
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(10)
        q = QHBoxLayout()
        q.setSpacing(10)
        q.addWidget(Glyph("ask", 26), 0, Qt.AlignmentFlag.AlignTop)
        ask = d.text_label(self.QUESTION, "H3", 1.0)
        q.addWidget(ask, 1)
        v.addLayout(q)
        v.addWidget(d.divider())
        a = QHBoxLayout()
        a.setSpacing(10)
        a.addWidget(Glyph("cite", 26), 0, Qt.AlignmentFlag.AlignTop)
        right = QVBoxLayout()
        right.setSpacing(8)
        right.addWidget(d.text_label(self.ANSWER, "Body", 0.96))
        chips = QHBoxLayout()
        chips.setSpacing(6)
        for cite in self.CITES:
            chips.addWidget(d.chip(cite, "accent"))
        chips.addStretch(1)
        right.addLayout(chips)
        a.addLayout(right, 1)
        v.addLayout(a)
        foot = d.text_label("Example. Every line of a real answer opens the moment it came from.", "Meta", 0.84)
        v.addWidget(foot)



class Num(QWidget):
    """A step number in a small accent circle."""

    def __init__(self, n, size=22):
        super().__init__()
        self.n = n
        self.setFixedSize(size, size)
        self.setAccessibleName(f"Step {n}")

    def paintEvent(self, _):
        d = _ui()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_c("accent_soft"))
        p.drawEllipse(QRectF(self.rect()))
        p.setPen(_c("accent"))
        p.setFont(d.font(0.8, QFont.Weight.DemiBold))
        p.drawText(QRectF(self.rect()), Qt.AlignmentFlag.AlignCenter, str(self.n))
