"""Get started: what Taset is (with an example answer), what it reads, the macOS switch, your agents.

Permissions are three short steps beside a drawing of the System Settings row to look for: a button
that opens the exact page (and adds Taset to its list), the Taset icon to drag in if it is missing,
and the switch to turn on. Each card turns green by itself once macOS reports the permission.
Screen Recording is optional and folded away. Layout rules: docs/design/NEO_UI.md.
"""

from __future__ import annotations

import sys

from PySide6.QtCore import QMimeData, QPoint, QProcess, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QDrag, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileIconProvider,
    QHBoxLayout,
    QLabel,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtCore import QFileInfo

from . import mac_permissions as perms

PERMISSIONS = {
    "accessibility": {
        "title": "Read the window in front",
        "why": "Taset reads the text of the window you're using: pages, documents and chats. It never reads "
               "keystrokes, the clipboard or password fields.",
        "request": perms.request_accessibility,
        "relaunch": False,
    },
    "screen": {
        "title": "Read apps that hide their text",
        "why": "Optional. Some design, video and remote-desktop apps don't share their text. With this, Taset "
               "reads the words in that one window instead. macOS asks you to reopen Taset afterwards.",
        "request": perms.request_screen,
        "relaunch": True,
    },
}

def _ui():
    from . import desktop
    return desktop


def app_icon(size=56):
    bundle = perms.app_bundle()
    icon = QFileIconProvider().icon(QFileInfo(str(bundle))) if bundle else QApplication.windowIcon()
    if icon.isNull():
        icon = QIcon.fromTheme("application-x-executable")
    return icon.pixmap(size, size)


class DragIcon(QLabel):
    """The Taset app icon. Dragging it into a System Settings privacy list adds Taset there."""

    def __init__(self, size=56):
        super().__init__()
        self.setPixmap(app_icon(size))
        self.setFixedSize(size + 8, size + 8)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip("Drag me into the list in System Settings")
        self.setAccessibleName("Taset app icon, drag into System Settings")
        self._start = None

    def mousePressEvent(self, event):
        self._start = event.position().toPoint()

    def mouseMoveEvent(self, event):
        bundle = perms.app_bundle()
        if not bundle or self._start is None:
            return
        if (event.position().toPoint() - self._start).manhattanLength() < QApplication.startDragDistance():
            return
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(bundle))])
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.setPixmap(self.pixmap())
        drag.setHotSpot(QPoint(self.pixmap().width() // 2, self.pixmap().height() // 2))
        drag.exec(Qt.DropAction.CopyAction)


def relaunch(window):
    """Reopen Taset (needed after Screen Recording is turned on)."""
    bundle = perms.app_bundle()
    if bundle:
        QProcess.startDetached("/bin/sh", ["-c", f'sleep 1; open -n "{bundle}"'])
    window.close()
    QApplication.quit()


class PermissionCard(QWidget):
    """One macOS permission: what it is for, three short steps beside a drawing of the settings row, and a
    status that turns green by itself."""

    def __init__(self, window, kind, on_change=None):
        super().__init__()
        d = _ui()
        from .desktop_visuals import Num, SettingsMock
        self.w, self.kind, self.on_change = window, kind, on_change
        spec = PERMISSIONS[kind]
        holder = perms.holder_name()
        pane = perms.pane_name(kind)
        open_button = d.button("Open System Settings", "primary", self.open,
                               accessible=f"Open {pane} in System Settings")
        card = d.card()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)
        v = QVBoxLayout(card)
        v.setContentsMargins(22, 18, 22, 18)
        v.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(d.heading(spec["title"], 3), 1)
        self.chip = d.chip("")
        head.addWidget(self.chip)
        v.addLayout(head)
        v.addWidget(d.text_label(spec["why"], "Body", 0.93))

        self.steps = QWidget()
        row = QHBoxLayout(self.steps)
        row.setContentsMargins(0, 8, 0, 0)
        row.setSpacing(22)
        left = QVBoxLayout()
        left.setSpacing(9)
        for n, text in enumerate((f"Open {pane} in System Settings", f"Find {holder} in the list",
                                  "Turn its switch on"), 1):
            line = QHBoxLayout()
            line.setSpacing(10)
            line.addWidget(Num(n))
            line.addWidget(d.text_label(text, "Body", 0.95), 1)
            left.addLayout(line)
        left.addSpacing(4)
        left.addWidget(open_button, 0, Qt.AlignmentFlag.AlignLeft)
        hint = QHBoxLayout()
        hint.setSpacing(8)
        if perms.app_bundle():
            hint.addWidget(DragIcon(34))
            hint.addWidget(d.text_label("Not in the list? Drag this icon into it.", "Meta", 0.86), 1)
        else:
            hint.addWidget(d.text_label("Taset is running from your terminal, so the terminal needs this.",
                                        "Meta", 0.86), 1)
        left.addLayout(hint)
        left.addStretch(1)
        row.addLayout(left, 5)
        self.mock = SettingsMock(pane, holder, app_icon(40))
        row.addWidget(self.mock, 6, Qt.AlignmentFlag.AlignTop)
        v.addWidget(self.steps)

        self.stale = QWidget()
        stale = QHBoxLayout(self.stale)
        stale.setContentsMargins(0, 2, 0, 0)
        stale.addWidget(d.text_label(
            "Switched on but still not allowed? An older copy of Taset is in the list. Remove it, then switch "
            "this one on.", "Meta", 0.86), 1)
        stale.addWidget(d.button("Remove old entry", "quiet", self.reset))
        self.stale.setVisible(False)
        v.addWidget(self.stale)
        self.reopen = d.button("Reopen Taset", "primary", lambda: relaunch(self.w))
        self.reopen.setVisible(False)
        v.addWidget(self.reopen, 0, Qt.AlignmentFlag.AlignLeft)
        self.granted = None
        self.opened = False
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    def open(self):
        spec = PERMISSIONS[self.kind]
        try:
            spec["request"]()  # macOS's own prompt; also lists Taset in the pane
        except Exception:
            pass
        QDesktopServices.openUrl(QUrl(perms.PANES[self.kind]))
        self.opened = True
        self.stale.setVisible(self.granted is False and perms.app_bundle() is not None)

    def reset(self):
        from PySide6.QtWidgets import QMessageBox
        try:
            perms.reset(self.kind)
        except Exception as exc:
            QMessageBox.warning(self, "Remove old entry", f"macOS did not remove the entry: {exc}")
            return
        self.open()

    def refresh(self):
        d = _ui()
        now = perms.status()[self.kind]
        if now == self.granted:
            return
        self.granted = now
        d.set_chip(self.chip, "Allowed" if now else "Not allowed yet", "accent" if now else "warn")
        self.mock.set_granted(now)
        self.steps.setVisible(not now)
        self.stale.setVisible(not now and self.opened and perms.app_bundle() is not None)
        self.reopen.setVisible(bool(now and PERMISSIONS[self.kind]["relaunch"] and self.opened))
        if self.on_change:
            self.on_change(self.kind, now)


def optional_screen(window):
    """Screen Recording, folded under one line because Taset works without it."""
    d = _ui()
    box = QWidget()
    v = QVBoxLayout(box)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(8)
    card = PermissionCard(window, "screen")
    toggle = d.button("", None)
    toggle.setObjectName("Disclosure")
    toggle.setCheckable(True)

    def flip(open_):
        toggle.setText(("⌄  " if open_ else "›  ") + "Optional: also read apps that hide their text")
        card.setVisible(open_)

    toggle.toggled.connect(flip)
    flip(bool(card.granted))
    toggle.setChecked(bool(card.granted))
    v.addWidget(toggle, 0, Qt.AlignmentFlag.AlignLeft)
    v.addWidget(card)
    box.card = card
    return box


class PermissionsDialog(QDialog):
    """The permission guide on its own, opened from "Fix it…" and the recording card."""

    def __init__(self, window):
        super().__init__(window)
        d = _ui()
        self.setWindowTitle("Allow recording")
        v = QVBoxLayout(self)
        v.setContentsMargins(28, 24, 28, 20)
        v.setSpacing(14)
        v.addWidget(d.heading("Allow Taset in System Settings", 2))
        v.addWidget(d.text_label("macOS asks you once. This page checks by itself and turns green when it worked.",
                                 "Lede"))
        v.addWidget(PermissionCard(window, "accessibility"))
        v.addWidget(optional_screen(window))
        v.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(d.button("Done", "primary", self.accept))
        v.addLayout(row)
        self.setMinimumWidth(780)
        self.resize(780, max(600, self.sizeHint().height()))


class GetStarted(QDialog):
    """First run in four short steps: what Taset is, what it reads, the macOS switch, your agents."""

    STEPS = ("What it is", "Your control", "Allow macOS", "Your agents")

    def __init__(self, window):
        super().__init__(window)
        d = _ui()
        from .desktop_visuals import StepDots
        self.w = window
        self.setWindowTitle("Get started with Taset")
        self.resize(840, 700)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(34, 22, 34, 20)
        outer.setSpacing(10)
        self.progress = StepDots(self.STEPS)
        outer.addWidget(self.progress)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)
        self.stack.addWidget(self._welcome())
        self.stack.addWidget(self._control())
        self.stack.addWidget(self._permissions())
        self.stack.addWidget(self._agents())
        bar = QHBoxLayout()
        self.back = d.button("Back", "quiet", lambda: self.show_step(self.stack.currentIndex() - 1))
        bar.addWidget(self.back)
        bar.addStretch(1)
        self.skip = d.button("Skip", "quiet", lambda: self.show_step(self.stack.currentIndex() + 1))
        bar.addWidget(self.skip)
        self.next = d.button("Continue", "primary", lambda: self.show_step(self.stack.currentIndex() + 1))
        bar.addWidget(self.next)
        outer.addLayout(bar)
        self.show_step(0)

    def show_step(self, index):
        if index >= self.stack.count():
            self.accept()
            self.w.go("today")
            return
        index = max(0, index)
        self.stack.setCurrentIndex(index)
        self.progress.set_index(index)
        last = index == self.stack.count() - 1
        self.back.setVisible(index > 0)
        self.skip.setVisible(index in (1, 2))
        self.next.setText("Finish" if last else "Get started" if index == 0 else "Continue")
        if last:
            self._fill_agents()

    def _page(self, title, lede):
        d = _ui()
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 10, 0, 0)
        v.setSpacing(14)
        v.addWidget(d.heading(title, 1))
        v.addWidget(d.text_label(lede, "Lede", 1.05))
        return page, v

    def _welcome(self):
        d = _ui()
        from .desktop_visuals import AnswerDemo, point
        page, v = self._page("Taset remembers your workday",
                             "So you, and the AI agents you work with, never start from zero.")
        pains = QHBoxLayout()
        pains.setSpacing(18)
        pains.addWidget(point("cite", "Find what you saw, decided or promised",
                              "Across every app, with the moment it happened."), 1)
        pains.addWidget(point("ask", "Stop re-explaining your work to AI",
                              "Claude, Codex and others read your memory when you let them."), 1)
        v.addLayout(pains)
        v.addSpacing(4)
        v.addWidget(AnswerDemo())
        v.addStretch(1)
        v.addWidget(d.text_label("Setup takes about a minute.", "Meta", 0.88))
        return page

    def _control(self):
        d = _ui()
        from . import recorder
        from .desktop_visuals import point
        page, v = self._page("You stay in control",
                             "Taset records quietly while it's open, and only for you.")
        for kind, title, text in (
                ("see", "Reads the window you're using",
                 "Its text, a few times a minute. No video, no audio unless you start a meeting recording."),
                ("never", "Never reads private things",
                 "Keystrokes, the clipboard, password fields, password managers, sign-in and payment pages."),
                ("local", "Stays on this Mac",
                 "Agents see only what you share. Pause, exclude apps or delete anything, any time.")):
            v.addWidget(point(kind, title, text))
        card = d.card()
        row = QHBoxLayout(card)
        row.setContentsMargins(18, 14, 18, 14)
        self.record_switch = d.Switch("Record my screen while Taset is open")
        self.record_switch.setChecked(recorder.settings(self.w.store)["on"])
        self.record_switch.clicked.connect(self._record)
        row.addWidget(self.record_switch)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        texts.addWidget(d.text_label("Record my screen while Taset is open", "H3"))
        self.record_note = d.text_label("You can change this in Settings.", "Meta", 0.86)
        texts.addWidget(self.record_note)
        row.addLayout(texts, 1)
        v.addSpacing(4)
        v.addWidget(card)
        v.addStretch(1)
        return page

    def _record(self, on):
        card = getattr(self.w, "recording_card", None)
        if card:
            card.toggle(on)
        from . import recorder
        now = recorder.settings(self.w.store)["on"]
        self.record_switch.setChecked(now)
        self.record_note.setText("Recording is on. Next, let macOS allow it." if now
                                 else "Off. You can turn it on later in Settings.")

    def _permissions(self):
        page, v = self._page("Allow Taset in System Settings",
                             "macOS asks you once. This page checks by itself and turns green when it worked.")
        v.addWidget(PermissionCard(self.w, "accessibility"))
        v.addWidget(optional_screen(self.w))
        v.addStretch(1)
        return page

    def _agents(self):
        d = _ui()
        page, v = self._page("Bring your agents",
                             "Chat with them inside Taset, or let them read your memory from the terminal or "
                             "their own app. Each signs in with its own account.")
        card = d.card()
        self.agent_list = QVBoxLayout(card)
        self.agent_list.setContentsMargins(22, 6, 22, 6)
        self.agent_list.setSpacing(0)
        v.addWidget(card)
        v.addWidget(d.text_label("Then try: open Chat and ask “What did I work on this morning?”", "Meta", 0.9))
        v.addStretch(1)
        return page

    def _fill_agents(self):
        from . import desktop_agent_ui as ui
        d = _ui()
        d.clear_layout(self.agent_list)
        rows = [r for r in ui.agents(self.w.home, force=True) if r["found"]]
        for i, r in enumerate(rows):
            if i:
                self.agent_list.addWidget(d.divider())
            if r.get("connected"):
                specs = [("Connected", "quiet", lambda: None)]
            else:
                specs = [("Connect", "primary", lambda row=r: ui.connect(self.w, row, self._agent_done))]
            self.agent_list.addWidget(ui.agent_row(self.w, r, specs))
        if not rows:
            self.agent_list.addWidget(d.text_label(
                "No agents found on this Mac yet. Connections lists the ones Taset supports and where to get them.",
                "Muted", 0.92))

    def _agent_done(self, agent_id):
        self._fill_agents()
        chat = getattr(self.w, "chat", None)
        if chat:
            chat.refresh_agents()
        hub = getattr(self.w, "connections", None)
        if hub:
            hub.refresh_agents()


def needs_permission():
    if sys.platform != "darwin":
        return False
    s = perms.status()
    return not (s["accessibility"] or s["screen"])
