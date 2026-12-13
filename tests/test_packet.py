import tempfile
import unittest
from taset_neo.store import Store
from taset_neo.retrieval import context_packet


class PacketTest(unittest.TestCase):
    def test_formulations_recover_synonym_and_share_scope(self):
        with tempfile.TemporaryDirectory() as home:
            store = Store(home, "project")
            try:
                for name, line, share in [
                    ("public", "The carrier waybill is blue", True),
                    ("private", "Secret shipping label draft", False),
                ]:
                    store.ingest(
                        name, [{"text": line, "locator": "quote"}], name, share
                    )
                self.assertEqual(
                    store.search("shipping label", agent=True)["status"], "insufficient"
                )
                packet = context_packet(
                    store, ["shipping label", "carrier waybill"], agent=True
                )
                self.assertEqual(
                    [item["source"] for item in packet["items"]], ["public"]
                )
                self.assertEqual(
                    store.evidence(packet["items"][0]["citation"], agent=True)["text"],
                    "The carrier waybill is blue",
                )
            finally:
                store.db.close()
