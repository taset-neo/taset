import tempfile
import unittest

from taset_neo.store import Store


class ChronologyTest(unittest.TestCase):
    def test_capture_time_not_reimport_time_and_legacy_backfill(self):
        with tempfile.TemporaryDirectory() as path:
            store = Store(path, "test")
            for name, date in [
                ("new", "2026-11-22T10:00:00Z"),
                ("late import", "2026-11-21T10:00:00Z"),
                ("undated", None),
            ]:
                store.ingest(
                    name,
                    [
                        {
                            "locator": "line",
                            "text": "receipt " + name,
                            "recorded_at": date,
                        }
                    ],
                    name,
                    True,
                )
            store.db.execute("DROP TABLE event_time")
            store.db.execute("DELETE FROM settings WHERE name='event_time_version'")
            store.db.close()
            store = Store(path, "test")
            try:
                hits = store.search(
                    "receipt", since="2026-11-22T02:00:00-08:00", agent=True
                )
                self.assertEqual([i["source"] for i in hits["items"]], ["new"])
                self.assertEqual(
                    len(store.search("receipt", until="2026-11-22T10:00:00Z")["items"]),
                    1,
                )
                self.assertEqual(len(store.search("receipt")["items"]), 3)
            finally:
                store.db.close()
