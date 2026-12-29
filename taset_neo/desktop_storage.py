"""Settings: how much memory is on this Mac, how long recordings are kept, and where the key is."""

from __future__ import annotations

from PySide6.QtWidgets import QComboBox, QMessageBox, QVBoxLayout, QWidget

from . import retention

KEY_TEXT = {
    "owner-file": "Excerpts are encrypted, and the key is a file in the workspace folder. That protects a copy of "
                  "the database alone, not this folder: anyone who can open your Mac account can read both.",
    "keychain": "Excerpts are encrypted, and the key is in your macOS Keychain.",
    "file": "Excerpts are encrypted with a key your organization supplies.",
    "dpapi": "Excerpts are encrypted, and the key is protected by your Windows account.",
}


def _ui():
    from . import desktop
    return desktop


def megabytes(n):
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{max(1, round(n / 1e6))} MB"


class StorageCard(QWidget):
    def __init__(self, window, row):
        super().__init__()
        d = _ui()
        self.w = window
        card = d.card()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)
        v = QVBoxLayout(card)
        v.setContentsMargins(22, 8, 22, 8)
        v.setSpacing(0)
        self.keep = QComboBox()
        self.keep.setAccessibleName("Keep recordings for")
        for value, label in retention.CHOICES:
            self.keep.addItem(label, value)
        self.keep.activated.connect(lambda _i: self.set_keep(self.keep.currentData()))
        v.addWidget(row("Keep recordings for",
                        "Screen recordings and agent work older than this are deleted from this Mac. Notes, files "
                        "and meetings you added yourself are always kept.", self.keep))
        v.addWidget(d.divider())
        self.free = d.button("Free up space", None, self.compact,
                             tip="Indexes repeated text once and gives unused space back to the disk. Nothing is forgotten")
        self.size_row = row("Memory on this Mac", "", self.free)
        v.addWidget(self.size_row)
        v.addWidget(d.divider())
        self.key_row = row("Encryption", KEY_TEXT.get(window.store.key_storage, KEY_TEXT["owner-file"]), QWidget())
        v.addWidget(self.key_row)
        self.refresh()

    def refresh(self):
        store = self.w.store
        self.keep.blockSignals(True)
        self.keep.setCurrentIndex(max(0, self.keep.findData(retention.days(store))))
        self.keep.blockSignals(False)
        self.size_row.body.setText(f"{megabytes(retention.size(store))} in this workspace. It grows as you record.")
        self.size_row.body.setVisible(True)

    def set_keep(self, keep_days, confirm=True):
        store = self.w.store
        if keep_days == retention.days(store):
            return
        old = len(retention.expired(store, keep_days=keep_days)) if keep_days else 0
        if old and confirm:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("Keep recordings for")
            box.setText(f"Delete recordings older than {dict(retention.CHOICES)[keep_days]}?")
            box.setInformativeText(f"{old} recording{'s' if old != 1 else ''} and agent session"
                                   f"{'s' if old != 1 else ''} will be deleted now, and older ones as they age. "
                                   "This cannot be undone.")
            agree = box.addButton("Delete and keep " + dict(retention.CHOICES)[keep_days], QMessageBox.ButtonRole.DestructiveRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(QMessageBox.StandardButton.Cancel)
            box.exec()
            if box.clickedButton() is not agree:
                return self.refresh()
        retention.configure(store, keep_days)
        self.refresh()
        if not old:
            self.w.say("Recordings are kept " + ("forever." if not keep_days else
                                                 f"for {dict(retention.CHOICES)[keep_days]}."), tone="accent")
            return

        def done(result):
            self.w.refresh()
            self.refresh()
            self.w.say(f"Deleted {result['deleted']} old recording{'s' if result['deleted'] != 1 else ''}.", tone="accent")
        self.w.run_job("Deleting old recordings…", lambda s, _p: retention.prune(s), done)

    def compact(self):
        self.free.setEnabled(False)

        def done(result):
            self.free.setEnabled(True)
            self.refresh()
            saved = max(0, result["bytes_before"] - result["bytes_after"])
            self.w.say(f"Freed {megabytes(saved)}." if saved >= 1e6 else "Already compact.", tone="accent")

        def failed(message):
            self.free.setEnabled(True)
            self.w.say(f"Could not free space right now: {message}", tone="danger")
        self.w.run_job("Freeing space… this can take a few minutes, and recording waits", lambda s, _p: s.compact(), done, failed)
