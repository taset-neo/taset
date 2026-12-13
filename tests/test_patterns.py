import json
from pathlib import Path
import tempfile
import unittest

from taset_neo import patterns
from taset_neo.inputs import read_input
from taset_neo.store import Store


class DiscoveryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.store = Store(directory.name, "work")
        self.addCleanup(self.store.db.close)
        patterns.initialize(self.store)
        self.store.setting_set("learning", "on")

    def add_session(self, name, day, episode, role="user", format="claude"):
        path = self.directory / (name + ".jsonl")
        records = []
        if format == "codex":
            records.append({"type": "session_meta", "payload": {"id": episode}})
        for minute, request in enumerate(["Please review the invoice exceptions for this week", "Draft the controller memo"]):
            time = f"2026-11-{day:02d}T09:{minute:02d}:00Z"
            if format == "claude":
                record = {"type": role, "sessionId": episode, "timestamp": time,
                          "message": {"role": role, "content": request}}
            else:
                record = {"type": "response_item", "timestamp": time, "payload":
                          {"type": "message", "role": role, "content": [{"type": "input_text", "text": request}]}}
            records.append(record)
        path.write_text("\n".join(map(json.dumps, records)))
        _, kind, spans = read_input(path)
        receipt = self.store.ingest(name, spans, str(path), False, kind)
        patterns.index_session(self.store, receipt["source"], receipt["revision"], spans)
        return receipt["source"]

    def test_repeated_requests_must_span_independent_episodes_and_days(self):
        self.add_session("first", 10, "alpha")
        self.add_session("copied", 12, "alpha")
        self.add_session("second", 15, "beta", format="codex")
        self.add_session("assistant-only", 18, "gamma", role="assistant")
        self.assertEqual(patterns.suggestions(self.store), [])
        last = self.add_session("third", 20, "delta")
        [proposal] = patterns.suggestions(self.store)
        self.assertEqual(proposal["stages"], ["review invoice exceptions", "draft controller memo"])
        for item in proposal["observations"]:
            self.assertIn("invoice", self.store.evidence(item["citation"])["text"])
            self.assertIn("memo", self.store.evidence(item["next_citation"])["text"])
        self.store.delete(last)
        self.assertEqual(patterns.suggestions(self.store), [])
