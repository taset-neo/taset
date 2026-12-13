import tempfile
import unittest

from taset_neo import semantic
from taset_neo.store import Store


def vectorize(texts):
    return "fixture", [
        [1.0, 0.0, 0.0] if "parcel" in t or "shipment" in t else [0.0, 1.0, 0.0]
        for t in texts
    ]


class SemanticIndex(unittest.TestCase):
    def test_scope_citations_erasure_and_rebuilds(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Store(tmp, "test")
            try:
                shared = s.ingest(
                    "sample",
                    [{"text": "parcel dispatch", "locator": "line"}],
                    "shared",
                    True,
                )
                s.ingest(
                    "sensitive",
                    [{"text": "parcel restricted", "locator": "line"}],
                    "sensitive",
                    False,
                )
                self.assertEqual(semantic.build(s, vectorize)["newly_indexed"], 2)
                self.assertEqual(semantic.build(s, vectorize)["newly_indexed"], 0)
                only = semantic.search(s, "shipment", agent=True, encode=vectorize)[
                    "items"
                ]
                self.assertEqual([row["source"] for row in only], ["sample"])
                s.delete(shared["source"])
                self.assertEqual(
                    semantic.search(s, "shipment", agent=True, encode=vectorize)[
                        "items"
                    ],
                    [],
                )
                semantic.disable(s)
                self.assertFalse(
                    s.db.execute("SELECT * FROM embedding_bucket").fetchall()
                )
            finally:
                s.db.close()
