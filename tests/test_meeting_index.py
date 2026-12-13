import json
from pathlib import Path
import tempfile
import unittest

from taset_neo import meeting, decisions
from taset_neo.store import Store


class MeetingEvidence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.store = Store(self.folder / "home", "test")
        self.addCleanup(self.store.db.close)
        self.at = "2026-11-25T12:00:00+00:00"
        (self.folder / "session.json").write_text(json.dumps({"format": 1, "app": "fixture", "id": "test-meeting"}))
        events = [{"type": "screen", "text": "Atlas timeline", "captured_at": self.at},
                  {"type": "finished", "started_at": self.at, "tracks": {
                      "system": {"samples": 16000, "offset_ms": 500},
                      "microphone": {"samples": 16000, "offset_ms": 1000}}}]
        (self.folder / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
        for name in ["system", "microphone"]:
            (self.folder / (name + ".wav")).write_bytes(b"fixture" * 10)

    def test_alignment_retry_and_privacy(self):
        def decode(path):
            return {"spans": [{"text": "Atlas " + path.stem, "start_ms": 250, "end_ms": 800}]}
        result = meeting.index(self.store, self.folder, decode)
        self.assertEqual(3, len(result["sources"]))
        self.assertEqual([], result["warnings"])
        self.assertEqual(3, len(meeting.index(self.store, self.folder, decode)["sources"]))
        records = {x["channel"]: x for x in self.store.search("Atlas")["items"]}
        self.assertEqual(set(records), {"screen", "system", "microphone"})
        self.assertTrue(records["system"]["captured_at"].endswith("00.750000+00:00"))
        self.assertTrue(records["microphone"]["captured_at"].endswith("01.250000+00:00"))
        self.assertFalse(self.store.search("Atlas", agent=True)["items"])

    def test_retry_after_deletion_and_interrupted_event(self):
        decode = lambda path: {"spans": [{"text": "Atlas recovery"}]}
        first = meeting.index(self.store, self.folder, decode)
        self.store.delete(first["sources"][0])
        events = self.folder / "events.jsonl"
        events.write_text(events.read_text().splitlines()[0] + '\n{"type":"fin')
        (self.folder / "diagnostics.txt").write_text("warning: microphone reported buffer glitches\n")
        retry = meeting.index(self.store, self.folder, decode)
        self.assertEqual(first["sources"][1:], retry["sources"])
        for phrase in ["interrupted", "incomplete", "buffer glitches", "previously deleted"]:
            self.assertIn(phrase, " ".join(retry["warnings"]))

    def test_reviewed_decisions_expire_with_evidence(self):
        def add(name, text, outcome, split):
            r = self.store.ingest(name, [{"text": text, "locator": "test"}], name)
            ref = r["source"] + ".1.1"
            decisions.label(self.store, "release", ref, outcome, split)
            return r["source"]
        a = add("a", "red pending unresolved invoice", "hold", "training")
        add("b", "green approved signed receipt", "publish", "training")
        add("c", "red pending unresolved invoice review", "hold", "held-out")
        self.assertEqual(decisions.evaluate(self.store, "release")["correct"], 1)
        self.assertEqual(decisions.suggest(self.store, "release", "red pending invoice")["label"], "hold")
        self.store.delete(a)
        self.assertIsNone(decisions.suggest(self.store, "release", "red pending invoice")["label"])
