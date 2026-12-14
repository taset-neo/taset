"""Native journey: record a meeting with and without the microphone, then read its health.

Offscreen Qt, an isolated synthetic workspace and a stand-in recorder script. No window is captured,
no audio device is opened and no permission is requested; the stand-in only writes what a recorder
honouring the request would write, so the journey proves the choice reaches the recorder, the saved
record, the search index and the health page.
"""
import json
import os
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog

from taset_neo import meeting
from taset_neo.desktop import Window, apply_theme
from taset_neo.desktop_capture import MeetingDialog
from taset_neo.store import Store

RECORDER = textwrap.dedent('''
    import json, sys, wave
    argv = sys.argv[1:]
    folder = [a for a in argv if not a.startswith("--")][-1]
    wanted = "--no-microphone" not in argv
    json.dump(argv, open(folder + "/argv.json", "w"))
    tracks = ["system"] + (["microphone"] if wanted else [])
    for name in tracks:
        with wave.open(f"{folder}/{name}.wav", "wb") as w:
            w.setparams((1, 2, 16000, 0, "NONE", "x"))
            w.writeframes(b"\\x01\\x00" * 16000)
    started = "2026-12-01T12:00:00+00:00"
    print(json.dumps({"type": "ready", "started_at": started, "tracks": tracks}), flush=True)
    print(json.dumps({"type": "screen", "text": "Budget review agenda", "captured_at": started}), flush=True)
    print(json.dumps({"type": "finished", "started_at": started, "ended_at": started, "duration_ms": 1000,
                      "reason": "seconds", "error": None,
                      "tracks": {t: {"samples": 16000, "offset_ms": 0, "gap_filled_ms": 0} for t in tracks}}), flush=True)
''')


def wait_for(test, what="state"):
    until = time.monotonic() + 20
    while not test():
        if time.monotonic() >= until:
            raise AssertionError(f"did not reach: {what}")
        QTest.qWait(20)


def transcribe(path):
    return {"spans": [{"text": f"Atlas {path.stem} decision.", "start_ms": 0, "end_ms": 500}]}


def record_once(window, home, parent, recorder, microphone, shot):
    dialog = MeetingDialog(window, home, "journey")
    wait_for(lambda: dialog.choices.count() == 1, "window list")
    assert dialog.mic.isChecked(), "the microphone stays on by default"
    assert "Your microphone is recorded separately" in dialog.status.text()
    assert dialog.consent.text() == "Everyone has agreed to this recording"
    if not microphone:
        dialog.mic.click()
        assert "never opened or asked for" in dialog.status.text(), dialog.status.text()
        assert "meeting output and window text only" in dialog.consent.text()
        dialog.consent.click()
        dialog.frames.click()
        assert not dialog.consent.isChecked() and not dialog.start.isEnabled()
        assert "window text and images" in dialog.consent.text()
        dialog.frames.click()
    shot(f"mic-{'on' if microphone else 'off'}-dialog", dialog)
    dialog.consent.click()
    assert dialog.start.isEnabled()
    with mock.patch.object(QFileDialog, "getExistingDirectory", return_value=str(parent)):
        dialog.start.click()
    assert not dialog.mic.isEnabled(), "the choice is locked while recording"
    wait_for(lambda: not dialog.active, "recording finished")
    text = dialog.status.text()
    assert "Searchable sources:" in text, text
    dialog.reject()
    folders = sorted(parent.glob("Taset meeting *"), key=lambda p: p.stat().st_mtime)
    return folders[-1]


def run(shots=None):
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryDirectory() as home:
        scratch = Path(scratch)
        recorder = scratch / "recorder.py"
        recorder.write_text(RECORDER)
        parent = scratch / "recordings"
        parent.mkdir()
        store = Store(home, "journey")
        window = Window(home, "journey", store)
        window.resize(1180, 780)
        window.show()

        def shot(name, widget=None):
            if shots:
                QTest.qWait(80)
                (widget or window).grab().save(str(Path(shots) / f"{name}.png"))

        listing = [{"window": 7, "pid": 42, "app": "zoom.us", "title": "Weekly sync"}]
        try:
            with mock.patch.object(meeting, "backend", lambda: [sys.executable, str(recorder), "record"]), \
                    mock.patch.object(meeting, "windows", lambda: listing), \
                    mock.patch.object(meeting, "local_speech", transcribe):
                both = record_once(window, home, parent, recorder, True, shot)
                only = record_once(window, home, parent, recorder, False, shot)
            assert both != only

            # What the recorder was asked, and what reached disk.
            assert "--no-microphone" not in json.loads((both / "argv.json").read_text())
            assert (both / "microphone.wav").is_file()
            assert "--no-microphone" in json.loads((only / "argv.json").read_text())
            assert not (only / "microphone.wav").exists() and (only / "system.wav").is_file()
            assert json.loads((only / "session.json").read_text())["microphone"] is False
            assert json.loads((both / "session.json").read_text())["microphone"] is True

            # Search: the output-only meeting has no microphone evidence at all.
            window.refresh()
            reader = Store(home, "journey")
            only_id = json.loads((only / "session.json").read_text())["id"]
            both_id = json.loads((both / "session.json").read_text())["id"]
            for sid, expected in ((only_id, {"system"}), (both_id, {"system", "microphone"})):
                found = {c for c in ("system", "microphone")
                         if reader.db.execute("SELECT 1 FROM source WHERE ident=?",
                                              (reader.tag("identity", f"meeting/{sid}/{c}".encode()),)).fetchone()}
                assert found == expected, (sid, found)
            reader.db.close()

            # Health: both are complete; the output-only one says why it has no microphone track.
            window.go("timeline")
            page = window.timeline
            page.show_day("2026-12-01")
            page.tabs.setCurrentIndex(page.HEALTH)
            wait_for(lambda: len(page.health_records) == 2, "two health records")
            states = {r["id"]: r for r in page.health_records}
            assert all(r["state"] == "complete" and not r["warnings"] for r in states.values()), states
            assert states[only_id]["microphone"] is False and states[both_id]["microphone"] is True
            for row, r in enumerate(page.health_records):
                page.health_list.setCurrentRow(row)
                detail = page.health_detail.toPlainText()
                if r["id"] == only_id:
                    assert "turned off for this meeting, never opened" in detail, detail
                    assert "no audio" not in detail and "No warnings." in detail
                    shot("mic-off-health")
                else:
                    assert "Your microphone: continuous" in detail, detail
        finally:
            wait_for(lambda: not window.jobs and not window._reads, "background work to finish")
            window.close()
    print("meeting microphone journey: ok")


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else None)
