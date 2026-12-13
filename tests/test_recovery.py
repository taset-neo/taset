import shutil
import tempfile
import unittest
from pathlib import Path

from taset_neo import recovery
from taset_neo.store import Store


class Recovery(unittest.TestCase):
    def test_restore_preserves_live_revisions_and_rejects_deleted_ones(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            s = Store(root / "live", "desk")

            def add(label):
                return s.ingest(
                    label, [{"text": "Atlas " + label, "locator": "note"}], label, True
                )

            kept = add("keep")
            deleted = add("delete")
            edited = add("change")
            keys = root / "keys"
            recovery.backup(s, root / "one.zip", keys)
            s.delete(deleted["source"])
            s.revise(edited["source"], 1, agent=False)
            recovery.backup(s, root / "two.zip", keys)
            self.assertNotIn(b"Atlas keep", (root / "one.zip").read_bytes())
            with self.assertRaises(ValueError):
                recovery.restore(s, root / "one.zip", keys)
            s.db.close()
            shutil.move(root / "live", root / "quarantined")
            s = Store(root / "live", "desk")
            try:
                result = recovery.restore(s, root / "one.zip", keys)
                self.assertEqual(
                    result,
                    {"restored_private_sources": 1, "retired_revisions_skipped": 2},
                )
                self.assertEqual(
                    s.evidence(kept["source"] + ".1.1")["text"], "Atlas keep"
                )
                self.assertFalse(s.search("Atlas", agent=True)["items"])
                self.assertEqual(recovery.doctor(s)["integrity"], "ok")
                s.delete(kept["source"])
                self.assertFalse((keys / kept["source"]).exists())
            finally:
                s.db.close()
