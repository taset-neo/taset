"""Continuous recording controls: the Settings card, the exclusions editor and the sidebar chip."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QMessageBox,
    QPlainTextEdit,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from . import recorder

STATE_TEXT = {
    "starting": ("Starting recording…", "muted"),
    "recording": ("Recording", "accent"),
    "paused": ("Recording paused", "warn"),
    "off": ("Recording off", "muted"),
    "error": ("Recording stopped", "danger"),
    "no_permission": ("Recording stopped", "danger"),
    "imports paused": ("Recording waits", "warn"),
    "off by policy": ("Recording off by your organization", "muted"),
    "elsewhere": ("Recording in another Taset", "muted"),
}


def _ui():
    from . import desktop
    return desktop


def ensure_recorder(window):
    """One recorder per window; started whenever recording is on."""
    if getattr(window, "recorder", None) is None:
        window.recorder = recorder.Recorder(window.home, window.workspace)
    window.recorder.start()
    return window.recorder


def app_name(bundle):
    """com.apple.Safari -> Safari; plain names stay as they are."""
    from .activity import app_label
    return app_label(bundle)


def clock(at):
    """Epoch seconds or ISO time -> local HH:MM ('' when unknown)."""
    if not at:
        return ""
    if isinstance(at, str):
        from .chronology import instant
        at = instant(at)
    return datetime.fromtimestamp(at).strftime("%H:%M")


def describe(status):
    """(text, tone) for the recording state, with times people can act on."""
    state = status.get("state", "off")
    text, tone = STATE_TEXT.get(state, (state, "muted"))
    if state == "recording" and status.get("last_app"):
        text += f" · last {app_name(status['last_app'])} at {clock(status.get('last_at'))}"
    if state == "no_permission":
        since = f" at {clock(status['stopped_at'])}" if status.get("stopped_at") else ""
        text = f"Stopped{since}: needs your permission"
    if state == "error":
        text = "Stopped by an error"
    if state == "imports paused":
        text = "Waiting: imports are paused"
    return text, tone


def problem(status):
    """One sentence for a banner when recording is on but not saving anything, else None."""
    if status.get("state") == "no_permission":
        if not status.get("stopped_at"):  # nothing recorded yet: first run, not an update
            return ("Recording is on, but macOS hasn't allowed Taset to read the screen yet. It takes a minute, "
                    "and recording starts by itself once it's allowed.")
        return (f"Recording stopped at {clock(status['stopped_at'])}. macOS no longer lets Taset read the screen, "
                "which usually happens after an update. It takes a minute to fix, and recording starts again by "
                "itself.")
    if status.get("state") == "error":
        return f"Recording stopped because of an error: {status.get('error') or 'unknown'}. It tries again every minute."
    return None


def tray_icon(tone):
    """Taset's mark for the menu bar: Mira's notebook, with the recording state on its cover.

    A dot means recording, two bars paused, an exclamation mark stopped, and a bare cover starting
    or off. It is drawn in one colour as a mask, so macOS tints it to suit a light or dark menu bar.
    """
    pix = QPixmap(72, 72)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(2, 2)
    ink = QColor("#000000")
    pen = QPen(ink, 2.6)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(7.5, 4.5, 21, 27), 4, 4)
    p.drawLine(QPointF(13, 5), QPointF(13, 31))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ink)
    if tone == "accent":
        p.drawEllipse(QPointF(20.6, 18), 4, 4)
    elif tone == "warn":
        p.drawRoundedRect(QRectF(17.1, 13.5, 2.6, 9), 1, 1)
        p.drawRoundedRect(QRectF(21.6, 13.5, 2.6, 9), 1, 1)
    elif tone == "danger":
        p.drawRoundedRect(QRectF(19.3, 11.5, 2.6, 8.5), 1, 1)
        p.drawEllipse(QPointF(20.6, 23.6), 1.6, 1.6)
    p.end()
    icon = QIcon(pix)
    icon.setIsMask(True)
    return icon


class Tray:
    """Taset's light in the menu bar: recording state at a glance, pause, and a fix when it stops."""

    def __init__(self, window):
        self.w = window
        self.icon = QSystemTrayIcon(window)
        menu = QMenu(window)
        self.line = QAction("Recording off", menu)
        self.line.setEnabled(False)
        menu.addAction(self.line)
        menu.addSeparator()
        self.fix = menu.addAction("Allow access…", lambda: window.recording_card.permissions())
        self.toggle = menu.addAction("Pause 1 hour", lambda: window.recording_card.pause_or_resume())
        menu.addAction("Open Taset", self.open)
        menu.addSeparator()
        menu.addAction("Quit Taset Neo", window.quit_app)
        self.icon.setContextMenu(menu)
        self.icon.messageClicked.connect(lambda: window.recording_card.permissions())
        self.state = None

    def open(self):
        self.w.showNormal()
        self.w.raise_()
        self.w.activateWindow()

    def update(self, status, text, tone, on, paused):
        self.icon.setIcon(tray_icon(tone if on else "muted"))
        self.icon.setToolTip("Taset · " + text)
        self.line.setText(text)
        self.fix.setVisible(status.get("state") == "no_permission")
        self.toggle.setVisible(on)
        self.toggle.setText("Resume recording" if paused else "Pause 1 hour")
        self.icon.setVisible(on)
        state = status.get("state")
        if state == "no_permission" and self.state not in (None, "no_permission") and self.icon.supportsMessages():
            self.icon.showMessage("Taset stopped recording", problem(status) or text,
                                  QSystemTrayIcon.MessageIcon.Warning, 15000)
        self.state = state


class ExclusionsDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        d = _ui()
        self.w = window
        self.setWindowTitle("What recording skips")
        self.resize(560, 520)
        cfg = recorder.settings(window.store)
        v = QVBoxLayout(self)
        v.addWidget(d.heading("What recording skips", 2))
        v.addWidget(d.text_label(
            "Apps on this list are never captured. Web pages on these sites are read and discarded unsaved. "
            "Password fields are always skipped, and keystrokes and the clipboard are never read.", "Body"))
        if cfg["policy_apps"] or cfg["policy_sites"] or cfg["apps_only"]:
            parts = []
            if cfg["apps_only"]:
                parts.append("records only: " + ", ".join(cfg["apps_only"]))
            if cfg["policy_apps"]:
                parts.append("always skips apps: " + ", ".join(cfg["policy_apps"]))
            if cfg["policy_sites"]:
                parts.append("always skips sites: " + ", ".join(cfg["policy_sites"]))
            v.addWidget(d.text_label("Your organization's policy " + "; ".join(parts) + ". You can add to these, "
                                     "not remove them.", "Status"))
        v.addWidget(d.section("Apps (bundle identifiers, one per line)"))
        self.apps = QPlainTextEdit("\n".join(cfg["own_apps"]))
        self.apps.setAccessibleName("Excluded apps")
        v.addWidget(self.apps, 2)
        add = QHBoxLayout()
        self.add_running = d.button("Add an open app…", "quiet", self.pick_app)
        add.addWidget(self.add_running)
        add.addStretch(1)
        v.addLayout(add)
        v.addWidget(d.section("Sites (one per line, for example mybank.com)"))
        self.sites = QPlainTextEdit("\n".join(cfg["own_sites"]))
        self.sites.setAccessibleName("Excluded sites")
        v.addWidget(self.sites, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        v.addWidget(buttons)

    def pick_app(self):
        from PySide6.QtWidgets import QInputDialog
        from . import activity
        try:
            apps = [a["app"] for a in activity.available_apps()]
        except Exception as exc:
            QMessageBox.information(self, "Open apps", f"The open apps could not be listed: {exc}")
            return
        if not apps:
            return
        choice, ok = QInputDialog.getItem(self, "Add an open app", "App", apps, 0, False)
        if ok and choice:
            lines = [l for l in self.apps.toPlainText().splitlines() if l.strip()]
            if choice not in lines:
                self.apps.setPlainText("\n".join([*lines, choice]))

    def save(self):
        recorder.configure(self.w.store, apps=self.apps.toPlainText().splitlines(),
                           sites=self.sites.toPlainText().splitlines())
        if getattr(self.w, "recorder", None):
            self.w.recorder.nudge()
        self.accept()


class RecordingCard(QWidget):
    """Settings card: on/off with agreement, status, pause and exclusions."""

    def __init__(self, window, row):
        super().__init__()
        d = _ui()
        self.w = window
        card = d.card()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)
        v = QVBoxLayout(card)
        v.setContentsMargins(22, 8, 22, 12)
        v.setSpacing(4)
        self.switch = d.Switch("Record my screen continuously")
        self.switch.clicked.connect(self.toggle)
        v.addWidget(row(
            "Record my screen continuously",
            "Whichever window is in front, all day while Taset is open, so memory fills itself. Text is read "
            "from the screen (including what you type, as it appears), never from keystrokes. Password "
            "managers, sign-in pages and sites you exclude are skipped. Everything stays private until you "
            "share it.", self.switch))
        v.addWidget(d.divider())
        self.share_switch = d.Switch("Let agents read my recordings")
        self.share_switch.clicked.connect(self.toggle_share)
        self.share_row = row(
            "Let agents read my recordings",
            "Recordings start private. Turn this on so Claude Code, Codex and other agents connected to this "
            "workspace (in the app, a terminal or an editor) can search them. Every read is logged.",
            self.share_switch)
        v.addWidget(self.share_row)
        from . import login_item, mac_permissions
        self.bundle = mac_permissions.app_bundle()
        self.login_switch = None
        if login_item.available(self.bundle):
            v.addWidget(d.divider())
            self.login_switch = d.Switch("Open Taset when I log in")
            self.login_switch.setChecked(login_item.enabled())
            self.login_switch.clicked.connect(self.toggle_login)
            v.addWidget(row("Open Taset when I log in",
                            "Recording carries on after a restart. Taset starts in the menu bar without opening "
                            "its window. Closing the window never stops recording; Quit in the menu bar does.",
                            self.login_switch))
        row = QHBoxLayout()
        self.status = d.chip("")
        row.addWidget(self.status)
        self.allow = d.button("Allow access…", "primary", self.permissions,
                              tip="Step-by-step: let macOS allow Taset to read the screen")
        self.allow.setVisible(False)
        row.addWidget(self.allow)
        row.addStretch(1)
        self.pause = d.button("Pause 1 hour", "quiet", self.pause_or_resume)
        row.addWidget(self.pause)
        row.addWidget(d.button("What it skips…", "quiet", self.exclusions))
        v.addLayout(row)
        self.timer = QTimer(self)
        self.timer.setInterval(4000)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    def toggle(self, on):
        store = self.w.store
        if not on:
            recorder.configure(store, on=False)
            if getattr(self.w, "recorder", None):
                self.w.recorder.nudge()
            return self.refresh()
        shown = recorder.scope_text(store)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("Record continuously")
        box.setText("Turn on continuous recording?")
        box.setInformativeText(shown)
        agree = box.addButton("Agree and turn on", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is agree:
            recorder.configure(store, on=True, consent=shown)
            ensure_recorder(self.w).nudge()
            from .desktop_setup import needs_permission
            if needs_permission() and not getattr(self, "in_tour", False):
                QTimer.singleShot(50, self.permissions)
        self.refresh()

    def toggle_login(self, on):
        from . import login_item
        try:
            login_item.set_enabled(on, self.bundle)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Open at login", f"Taset could not change this: {exc}")
        self.login_switch.setChecked(login_item.enabled())

    def permissions(self):
        from .desktop_setup import PermissionsDialog
        PermissionsDialog(self.w).exec()
        rec = getattr(self.w, "recorder", None)
        if rec:
            rec.nudge()
        self.refresh()

    def toggle_share(self, on):
        store = self.w.store
        if not on:
            recorder.share(store, False)
            return self.refresh()
        box = QMessageBox(self)
        box.setWindowTitle("Let agents read your recordings?")
        box.setText("Share new recordings with agents?")
        box.setInformativeText(recorder.SHARE_TEXT)
        agree = box.addButton("Agree and share", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is not agree:
            return self.refresh()
        try:
            recorder.share(store, True, consent=recorder.SHARE_TEXT)
        except ValueError as exc:
            QMessageBox.warning(self, "Recordings stay private", str(exc))
            return self.refresh()
        earlier = len(recorder.recordings(store, shared=False))
        if earlier and QMessageBox.question(
                self, "Share earlier recordings?",
                f"Also share the {earlier} recording{'s' if earlier != 1 else ''} made so far? "
                "If you choose No, only new recordings are shared.") == QMessageBox.StandardButton.Yes:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                count = recorder.share_past(store)
            finally:
                QApplication.restoreOverrideCursor()
            if hasattr(self.w, "say"):
                self.w.say(f"Shared {count} earlier recording{'s' if count != 1 else ''} with agents.")
        refresh = getattr(self.w, "refresh", None)
        if refresh:
            refresh()
        self.refresh()

    def _follow(self, saved):
        """New readings land in the background; refresh the window's pages at most every 30 s."""
        import time
        last = getattr(self, "_seen", (0, 0.0))
        if saved and saved != last[0] and time.monotonic() - last[1] >= 30:
            self._seen = (saved, time.monotonic())
            refresh = getattr(self.w, "refresh", None)
            if refresh and getattr(self.w, "state", None) is not None:
                refresh()

    def pause_or_resume(self):
        rec = getattr(self.w, "recorder", None)
        if not rec:
            return
        if rec.paused:
            rec.resume()
        else:
            rec.pause(60)
        self.refresh()

    def exclusions(self):
        ExclusionsDialog(self.w).exec()
        self.refresh()

    def refresh(self):
        d = _ui()
        cfg = recorder.settings(self.w.store)
        on = cfg["on"]
        self.switch.setEnabled(cfg["allowed"])
        self.switch.blockSignals(True)
        self.switch.setChecked(on)
        self.switch.blockSignals(False)
        self.switch.update()
        self.share_switch.blockSignals(True)
        self.share_switch.setChecked(cfg["share"])
        self.share_switch.blockSignals(False)
        self.share_switch.setEnabled(cfg["share_allowed"])
        self.share_switch.update()
        if not cfg["share_allowed"]:
            self.share_row.body.setText("Your organization keeps recordings private to you.")
        rec = getattr(self.w, "recorder", None)
        status = rec.status() if rec else {"state": "recording" if on else "off", "saved": 0}
        if not on:
            status = {"state": "off" if cfg["allowed"] else "off by policy"}
        text, tone = describe(status)
        d.set_chip(self.status, text, tone)
        self._follow(status.get("saved", 0))
        self.allow.setVisible(on and status.get("state") == "no_permission")
        self.pause.setVisible(on and rec is not None)
        self.pause.setText("Resume" if rec and rec.paused else "Pause 1 hour")
        if hasattr(self.w, "recording_chip"):
            d.set_chip(self.w.recording_chip, STATE_TEXT.get(status.get("state", "off"), (text, tone))[0], tone)
        if QSystemTrayIcon.isSystemTrayAvailable() and not getattr(self, "in_tour", False):
            if getattr(self, "tray", None) is None:
                self.tray = Tray(self.w)
            self.tray.update(status, text, tone, on, bool(rec and rec.paused))
        self.status_now = status
        changed = status.get("state") != getattr(self, "_last_state", None)
        self._last_state = status.get("state")
        if changed and getattr(self.w, "state", None) is not None and hasattr(self.w, "today"):
            self.w.today.show_recording(status)


def sidebar_chip(window):
    """A sidebar control that shows recording state and pauses or resumes on click."""
    b = QPushButton("Recording off")
    b.setObjectName("RecordingChip")
    b.setProperty("role", "chip")
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setToolTip("Click to pause or resume recording. Settings has the details.")

    def click():
        rec = getattr(window, "recorder", None)
        if not recorder.settings(window.store)["on"] or rec is None:
            window.go("controls")
            return
        rec.resume() if rec.paused else rec.pause(60)
        window.recording_card.refresh()
    b.clicked.connect(click)
    return b
