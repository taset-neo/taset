import json
from pathlib import Path
import tempfile
import unittest

from taset_neo.store import Store
from taset_neo import watch


class FollowTest(unittest.TestCase):
    def test_durable_scope_partial_writes_grants_corrections_deletion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "project"
            folder.mkdir()
            path = folder / "agent.jsonl"

            def line(text):
                return (
                    json.dumps(
                        {
                            "type": "user",
                            "sessionId": "alpha",
                            "message": {"role": "user", "content": text},
                        }
                    )
                    + "\n"
                )

            path.write_text(line("a cobalt invoice") + '{"type":')
            (folder / "link.jsonl").symlink_to(root / "unselected")
            s = Store(root / "library", "demo")
            watch.init(s)
            watch.add(s, folder)
            self.assertEqual(watch.sync(s)["imported"], 1)
            item = s.search("cobalt")["items"][0]
            sid, _, _ = item["citation"].split(".")
            self.assertFalse(s.search("cobalt", agent=True)["items"])
            s.revise(sid, 1, agent=True)
            s.db.close()
            s = Store(root / "library", "demo")
            try:
                path.write_text(line("a cobalt invoice") + line("amethyst ledger"))
                s.setting_set("capture", "off")
                self.assertEqual(watch.sync(s), {"paused": True})
                s.setting_set("capture", "on")
                self.assertEqual(watch.sync(s)["imported"], 1)
                new = s.search("amethyst", agent=True)["items"][0]
                s.revise(
                    sid, new["revision"], ref=new["citation"], text="corrected ledger"
                )
                with path.open("a") as f:
                    f.write(line("later observation"))
                self.assertEqual(watch.sync(s)["owner_changed"], 1)
                self.assertTrue(s.search("corrected")["items"])
                s.delete(sid)
                self.assertEqual(watch.sync(s)["deleted"], 1)
                self.assertFalse(s.search("cobalt")["items"])
            finally:
                s.db.close()
