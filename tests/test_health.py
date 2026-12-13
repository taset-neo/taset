import json
import tempfile
import unittest
from pathlib import Path

from taset_neo import health, meeting
from taset_neo.store import Store

START = "2026-11-25T12:00:00+00:00"


def decode(path):
    return {"spans": [{"text": "Atlas " + path.stem, "start_ms": 0}]}


class CaptureHealth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "home", "t")
        self.addCleanup(self.store.db.close)

    def folder(self, name, events, wavs=("system", "microphone"), diagnostics=None, meeting_id=None):
        path = self.root / name
        path.mkdir()
        (path / "session.json").write_text(json.dumps({"format": 1, "app": "Call", "id": meeting_id or name}))
        (path / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
        for track in wavs:
            (path / (track + ".wav")).write_bytes(b"x" * 100)
        if diagnostics:
            (path / "diagnostics.txt").write_text(diagnostics)
        return path

    def finished(self, **tracks):
        base = {"samples": 16000, "offset_ms": 0, "gap_filled_ms": 0}
        return {"type": "finished", "started_at": START, "ended_at": "2026-11-25T12:00:20+00:00",
                "duration_ms": 20000, "reason": "seconds", "error": None,
                "tracks": {"system": {**base, **tracks.get("system", {})},
                           "microphone": {**base, **tracks.get("microphone", {})}}}

    def record(self, path):
        meeting.index(self.store, path, decode)
        return health.captures(self.store)["captures"]

    def test_clean_meeting_is_complete(self):
        path = self.folder("ok", [{"type": "screen", "text": "Agenda", "captured_at": START}, self.finished()])
        (rec,) = self.record(path)
        self.assertEqual(("complete", "ok", []), (rec["state"], rec["level"], rec["warnings"]))
        self.assertEqual(20, rec["duration_s"])
        self.assertEqual(["screen", "system", "microphone"], rec["indexed"])
        self.assertEqual(1, rec["screen_observations"])
        self.assertTrue(rec["started"].endswith(("+00:00", "Z")) or "+" in rec["started"] or "-" in rec["started"][10:])

    def test_gaps_missing_marker_and_diagnostics_are_reported(self):
        path = self.folder("gappy", [{"type": "screen", "text": "Agenda", "captured_at": START},
                                      self.finished(system={"gap_filled_ms": 2500})],
                           diagnostics="warning: microphone reported buffer glitches\n")
        (rec,) = self.record(path)
        self.assertEqual("attention", rec["level"])
        joined = " ".join(rec["warnings"])
        self.assertIn("2.50 s of missing audio", joined)
        self.assertIn("buffer glitches", joined)
        self.assertEqual(2500, rec["tracks"]["system"]["gap_filled_ms"])

    def test_interrupted_recording_is_a_problem_but_keeps_evidence(self):
        path = self.folder("cut", [{"type": "screen", "text": "Agenda", "captured_at": START}])
        events = path / "events.jsonl"
        events.write_text(events.read_text() + '\n{"type":"fin')
        (rec,) = self.record(path)
        self.assertEqual(("incomplete", "problem"), (rec["state"], rec["level"]))
        self.assertTrue(any("interrupted" in w for w in rec["warnings"]))
        self.assertTrue(any("incomplete" in w for w in rec["warnings"]))
        self.assertEqual(1, rec["screen_observations"])

    def test_empty_track_and_unsearchable_audio(self):
        path = self.folder("quiet", [{"type": "screen", "text": "Agenda", "captured_at": START},
                                      self.finished(microphone={"samples": 0})], wavs=("system",))
        meeting.index(self.store, path, lambda p: {"spans": []})
        (rec,) = health.captures(self.store)["captures"]
        joined = " ".join(rec["warnings"])
        self.assertIn("microphone: no audio samples", joined)
        self.assertIn("system: audio saved but no speech is searchable", joined)

    def test_windows_style_finish_marker_has_no_false_sample_warning(self):
        path = self.folder("win", [{"type": "track", "track": "system", "captured_at": START},
                                    {"type": "track", "track": "microphone", "captured_at": START},
                                    {"type": "finished"}])
        (rec,) = self.record(path)
        self.assertEqual("complete", rec["state"])

    def test_moved_folder_and_time_filter(self):
        path = self.folder("moved", [self.finished()])
        self.record(path)
        later = self.folder("later", [{**self.finished(), "started_at": "2026-11-26T12:00:00+00:00"}], meeting_id="later")
        meeting.index(self.store, later, decode)
        both = health.captures(self.store)
        self.assertEqual(2, both["summary"]["total"])
        from taset_neo.chronology import instant
        only = health.captures(self.store, since=instant("2026-11-26T00:00:00+00:00"))
        self.assertEqual(["later"], [r["id"] for r in only["captures"]])
        for f in path.iterdir():
            f.unlink()
        path.rmdir()
        moved = next(r for r in health.captures(self.store)["captures"] if r["id"] != "later")
        self.assertEqual(("missing", "problem", False), (moved["state"], moved["level"], moved["folder_available"]))

    def test_activity_sessions_report_quiet_periods(self):
        base = 1_795_000_000
        from datetime import datetime, timezone
        for n, offset in enumerate([0, 10, 20, 30, 1000]):
            stamp = datetime.fromtimestamp(base + offset, timezone.utc).isoformat()
            self.store.ingest("Activity · Notes", [{"text": f"note {n}", "captured_at": stamp, "channel": "screen",
                                                  "locator": "l"}], f"activity:s1:{n:05d}", False, "window")
        recs = [r for r in health.captures(self.store)["captures"] if r["kind"] == "activity"]
        self.assertEqual(1, len(recs))
        self.assertEqual(5, recs[0]["observations"])
        self.assertEqual([970], [q["seconds"] for q in recs[0]["quiet_periods"]])

    def test_paused_imports_are_visible(self):
        self.store.setting_set("capture", "off")
        self.assertEqual("off", health.captures(self.store)["imports"])


if __name__ == "__main__":
    unittest.main()
