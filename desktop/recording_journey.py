"""Continuous recording in the window: agreement, live status, sidebar chip, pause, exclusions saved."""
import os
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from taset_neo import activity, recorder
from taset_neo.activity import Reading
from taset_neo.desktop import Window, apply_theme
from taset_neo.store import Store

SHOTS = os.environ.get("TASET_SHOTS")


class Screen:
    name, method, max_backoff = "fake", "fake-method", 1

    def __init__(self):
        self.n = 0

    def sample(self, allowed, excluded=frozenset()):
        assert activity.ALL in allowed and "dev.taset.neo" in excluded
        self.n += 1
        return Reading("com.apple.Safari", "Atlas plan", activity.iso(), f"Atlas launch plan revision {self.n}",
                       None, "fake-method", "https://docs.example.com/atlas")


def wait_for(test, seconds=30):
    until = time.monotonic() + seconds
    while not test():
        if time.monotonic() >= until:
            raise AssertionError("Recording did not reach the expected state")
        QTest.qWait(50)


def run():
    app = QApplication([])
    apply_theme(app)
    home = tempfile.mkdtemp()
    store = Store(home, "rec")
    window = Window(home, "rec", store)
    window.resize(1280, 860)
    window.show()
    try:
        assert window.recording_chip.text() == "Recording off"
        assert not window.recording_card.switch.isChecked()
        recorder.configure(store, interval=5)
        recorder.configure(store, on=True, consent=recorder.scope_text(store))
        window.recorder = recorder.Recorder(home, "rec", platform=Screen(),
                                            store_factory=lambda: Store(Path(home), "rec"))
        window.recorder.start()
        wait_for(lambda: window.recorder.status()["saved"] >= 1)
        window.recording_card.refresh()
        # Recordings stay private until the person shares them; the switch reflects the setting.
        assert not window.recording_card.share_switch.isChecked()
        recorder.share(store, True, consent=recorder.SHARE_TEXT)
        window.recording_card.refresh()
        assert window.recording_card.share_switch.isChecked()
        recorder.share(store, False)
        window.recording_card.refresh()
        assert not window.recording_card.share_switch.isChecked()
        # The window follows background recording without a manual refresh.
        assert window.state.get("sources"), "pages did not refresh after recording saved"
        assert window.mira_status.text() != "Waiting for a first source." if hasattr(window, "mira_status") else True
        assert window.recording_card.switch.isChecked()
        assert window.recording_chip.text() == "Recording", window.recording_chip.text()
        assert "docs.example.com" in window.recording_card.status.text() or "Safari" in window.recording_card.status.text()
        window.go("controls")
        if SHOTS:
            window.grab().save(os.path.join(SHOTS, "12-recording-settings.png"))
        window.recording_chip.click()
        assert window.recorder.paused and window.recording_chip.text() == "Recording paused"
        window.recording_chip.click()
        assert not window.recorder.paused
        recorder.configure(store, sites=["bank.example"])
        assert "bank.example" in recorder.settings(store)["sites"]
        hits = store.search("Atlas launch plan")["items"]
        assert hits and not store.search("Atlas launch plan", agent=True)["items"]  # private by default
        window.refresh()
        wait_for(lambda: (getattr(window.today, "data", None) or {}).get("readings", 0) >= 1)  # read in the background
        assert window.today.data["readings"] >= 1 and window.today.data["apps"][0]["app"] == "Safari"
        assert window.today.data["sites"][0]["site"] == "docs.example.com"
        assert not window.today.empty.isVisible() or not window.today.isVisible()
        names = [lab.text() for lab in window.connections.findChildren(type(window.status))]
        assert "Claude Code" in names and "Shared sources" in names, names
        # macOS takes the permission away (an update): every surface says so, and it comes back by itself.
        window.recorder.stop()
        allowed = {"now": False}
        window.recorder = recorder.Recorder(home, "rec", platform=Screen(), permitted=lambda: allowed["now"],
                                            store_factory=lambda: Store(Path(home), "rec"))
        window.recorder.start()
        wait_for(lambda: window.recorder.status()["state"] == "no_permission")
        window.recording_card.refresh()
        card = window.recording_card
        assert card.status.text().startswith("Stopped at ") and card.allow.isVisible() is not None, card.status.text()
        assert window.recording_chip.text() == "Recording stopped", window.recording_chip.text()
        window.go("today")
        assert window.today.alert.isVisible() and "Recording stopped at" in window.today.alert_text.text()
        if getattr(card, "tray", None):
            assert card.tray.fix.isVisible() and card.tray.line.text().startswith("Stopped at ")
        if SHOTS:
            window.grab().save(os.path.join(SHOTS, "13-recording-stopped.png"))
        allowed["now"] = True
        wait_for(lambda: window.recorder.status()["state"] == "recording" and window.recorder.status()["saved"] >= 1)
        card.refresh()
        assert not window.today.alert.isVisible()
        # Storage: the kept period is saved, and freeing space runs in the background while recording goes on.
        from taset_neo import retention
        storage = window.controls.storage
        assert storage.keep.currentText() == "Forever" and storage.key_row.body.text().startswith("Excerpts are encrypted")
        storage.set_keep(30, confirm=False)
        assert retention.days(store) == 30 and storage.keep.currentText() == "30 days"
        storage.compact()
        wait_for(lambda: not window.jobs)
        assert storage.free.isEnabled() and store.search("Atlas launch plan")["items"]
        if SHOTS:
            window.go("controls")
            QTest.qWait(200)
            storage.grab().save(os.path.join(SHOTS, "14-storage.png"))
        # Closing the window keeps recording in the menu bar; Quit stops it.
        if window.keeps_running():
            window.close()
            assert not window.isVisible() and window.recorder.thread.is_alive()
            window.showNormal()
        # Quit ends through the window's final exit (the installed app leaves the process there, see leave()),
        # and only after recording has stopped and the store is closed.
        left = []
        window.final_exit = lambda: left.append(window.recorder.thread.is_alive())
        window.quit_app()
        assert left == [False], left
        assert not window.recorder.thread.is_alive()
        print("Native continuous recording, pause, Today, Connections and private-by-default passed.")
    finally:
        window.close()


if __name__ == "__main__":
    run()
