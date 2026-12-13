"""Record a meeting the person starts: the window's text and audio, with everyone's agreement."""
from threading import Event

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QLabel, QSpinBox, QVBoxLayout)
from . import meeting
from .store import Store


class Job(QThread):
    result = Signal(object)
    failed = Signal(str)

    def __init__(self, task, parent):
        super().__init__(parent)
        self.task = task

    def run(self):
        try:
            self.result.emit(self.task())
        except Exception as exc:
            self.failed.emit(str(exc))


class MeetingDialog(QDialog):
    progress = Signal(str)

    def __init__(self, parent, home, workspace):
        super().__init__(parent)
        self.home, self.workspace = home, workspace
        self.job = None
        self.stop = Event()
        self.active = False
        self.setWindowTitle("Record a meeting")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        self.status = QLabel("Finding windows available for capture…")
        self.status.setWordWrap(True)
        self.progress.connect(self.status.setText)
        layout.addWidget(self.status)
        form = QFormLayout()
        self.choices = QComboBox()
        self.duration = QSpinBox()
        self.duration.setRange(1, 60)
        self.duration.setValue(5)
        self.duration.setSuffix(" min")
        form.addRow("&Window", self.choices)
        form.addRow("&Duration", self.duration)
        layout.addLayout(form)
        self.mic = QCheckBox("Also record my microphone")
        self.mic.setChecked(True)
        self.mic.setToolTip("Turn this off to capture only the meeting's output audio and the selected window. "
                            "The microphone is then never opened and its permission is never asked.")
        self.mic.toggled.connect(self.scope_changed)
        layout.addWidget(self.mic)
        self.frames = QCheckBox("Keep images of the selected window in my recording folder")
        self.frames.toggled.connect(self.scope_changed)
        layout.addWidget(self.frames)
        self.consent = QCheckBox("Everyone has agreed to this recording")
        self.consent.toggled.connect(lambda checked: self.start.setEnabled(checked and self.choices.count() > 0 and not self.active))
        layout.addWidget(self.consent)
        self.buttons = QDialogButtonBox()
        self.start = self.buttons.addButton("Start private capture", QDialogButtonBox.ButtonRole.AcceptRole)
        self.cancel = self.buttons.addButton("Close", QDialogButtonBox.ButtonRole.RejectRole)
        self.start.setEnabled(False)
        self.start.clicked.connect(self.begin)
        self.cancel.clicked.connect(self.reject)
        layout.addWidget(self.buttons)
        self.launch(meeting.windows, self.listed)

    def launch(self, task, done):
        self.job = Job(task, self)
        self.job.result.connect(done)
        self.job.failed.connect(self.error)
        self.job.start()

    def error(self, message):
        self.active = False
        self.start.setEnabled(False)
        self.cancel.setText("Close")
        self.status.setText(message)

    def listed(self, windows):
        for window in windows:
            self.choices.addItem(f"{window['app']} — {window['title']}", window)
        self.start.setEnabled(bool(windows) and self.consent.isChecked())
        if not windows:
            self.status.setText("No windows are available. Check Screen Recording permission in System Settings.")
        else:
            self.describe()

    def scope_changed(self):
        self.consent.setChecked(False)
        self.describe()

    def describe(self):
        if self.active or self.choices.count() == 0:
            return
        import sys
        scope = "Windows records all audio playing on the default output device." if sys.platform == "win32" else "Mac records output audio from the selected application."
        mic = ("Your microphone is recorded separately." if self.mic.isChecked()
               else "Your microphone is off: it is never opened or asked for, and no microphone file is made.")
        self.status.setText(f"{scope} {mic} Screen text and audio are saved unencrypted in the folder you choose. Deleting an indexed source leaves these originals there. Stop here at any time.")
        scope = "meeting output, window text and images" if self.frames.isChecked() else "meeting output and window text"
        self.consent.setText("Everyone has agreed to this recording" if self.mic.isChecked()
                             else f"Everyone has agreed to this recording ({scope} only)")

    def begin(self):
        choice = self.choices.currentData()
        seconds = self.duration.value() * 60
        save_frames = self.frames.isChecked()
        microphone = self.mic.isChecked()
        if not self.consent.isChecked():
            return
        folder = QFileDialog.getExistingDirectory(self, "Choose where to keep the meeting recording")
        if not folder:
            return
        self.consent.setEnabled(False)
        self.frames.setEnabled(False)
        self.mic.setEnabled(False)
        self.active = True
        self.cancel.setText("Stop capture")
        for w in [self.start, self.choices, self.duration]:
            w.setEnabled(False)
        self.status.setText("Switch to the selected window. Return here to stop early." +
                            ("" if microphone else " Your microphone is off."))
        def collect():
            store = Store(self.home, self.workspace)
            try:
                return meeting.record(store, choice, seconds, folder, self.stop.is_set, self.progress.emit,
                                      save_frames=save_frames, microphone=microphone)
            finally:
                store.db.close()
        self.launch(collect, self.completed)

    def completed(self, result):
        self.active = False
        self.cancel.setText("Close")
        self.start.setEnabled(False)
        warnings = "\n".join(result.get("warnings", []))
        self.status.setText(f"Local recording: {result['directory']}\nSearchable sources: {len(result.get('sources', []))}\n{result.get('status', '')} {warnings}".strip())

    def closeEvent(self, event):
        if self.job and self.job.isRunning():
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)

    def reject(self):
        if self.job and self.job.isRunning():
            if self.active:
                self.stop.set()
                self.status.setText("Stopping capture…")
            return
        super().reject()
