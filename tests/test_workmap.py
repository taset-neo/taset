import json
from pathlib import Path
import tempfile
import unittest
from taset_neo.inputs import read_input
from taset_neo.store import Store


class WorkMapTest(unittest.TestCase):
    def test_attribution_contested_and_retired(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "export.json"
            store = Store(tmp, "operator")
            try:
                node = {
                    "id": "r1",
                    "title": "Invoice review",
                    "when": "net > limit",
                    "then": {"action": "hold"},
                    "quote": {
                        "speaker": "reviewer",
                        "text": "Quarantine amber invoices",
                    },
                    "belief": {"status": "contested"},
                }
                data = {
                    "task": "ledger",
                    "version": 1,
                    "expert": "sample",
                    "pack_id": "ap",
                    "rules": [node],
                    "steps": [],
                    "guardrails": [],
                }

                def ingest():
                    p.write_text(json.dumps(data))
                    identity, kind, spans = read_input(p)
                    self.assertEqual(kind, "workmap")
                    return store.ingest(p.name, spans, identity, True, kind)

                first = ingest()
                self.assertTrue(ingest()["unchanged"])
                result = store.search("amber", agent=True)["items"][0]
                self.assertEqual(result["belief"], "contested")
                self.assertEqual(result["source_quote"], node["quote"]["text"])
                node["review"] = {"verdict": "retired"}
                data["version"] = 2
                self.assertEqual(ingest()["source"], first["source"])
                self.assertEqual(store.search("amber", agent=True)["items"], [])
            finally:
                store.db.close()
