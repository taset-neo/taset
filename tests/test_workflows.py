import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from taset_neo import workflows
from taset_neo.store import Store


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s = Store(self.tmp.name, "desk")
        self.addCleanup(self.s.db.close)
        self.source = self.s.ingest(
            "Atlas", [{"text": "Atlas closes Friday", "locator": "line 1"}], "issue:17"
        )

    def test_quiet_learning_requires_independent_days_and_sources(self):
        self.s.setting_set("learning", "on")
        day = time.time() - 4 * 86400
        for i in range(3):
            source = self.s.ingest(
                str(i), [{"text": "Atlas " + str(i), "locator": "note"}], str(i)
            )
            items = [self.s.evidence(source["source"] + ".1.1")]
            for _ in range(4):
                workflows.remember(self.s, "Atlas", items, when=day + i * 86400)
            if i < 2:
                self.assertFalse(workflows.suggestions(self.s))
        proposal = workflows.suggestions(self.s)[0]
        self.assertEqual(proposal["observed_days"], 3)
        self.assertEqual(proposal["distinct_sources"], 3)
        self.s.delete(items[0]["citation"].split(".")[0])
        self.assertFalse(workflows.suggestions(self.s))

    def test_stale_cancel_duplicate_and_recovery(self):
        p = workflows.preview(self.s, "Atlas")
        self.assertFalse(Path(p["target"]).exists())
        workflows.cancel(self.s, p["id"])
        with self.assertRaises(ValueError):
            workflows.approve(self.s, p["id"], p["digest"])
        p = workflows.preview(self.s, "Atlas")
        self.s.revise(
            self.source["source"], 1, ref=p["citations"][0], text="Atlas closes Monday"
        )
        with self.assertRaises(ValueError):
            workflows.approve(self.s, p["id"], p["digest"])
        p = workflows.preview(self.s, "Atlas")
        with self.assertRaises(ValueError):
            workflows.approve(self.s, p["id"], "old")
        real_link = workflows.filesystem.publish_link

        def die_after_link(a, b):
            real_link(a, b)
            raise OSError("simulated process interruption")

        with (
            patch.object(
                workflows.filesystem, "publish_link", side_effect=die_after_link
            ),
            self.assertRaises(OSError),
        ):
            workflows.approve(self.s, p["id"], p["digest"])
        self.assertEqual(workflows.recover(self.s)[0]["state"], "applied")
        self.assertEqual(
            workflows.approve(self.s, p["id"], p["digest"])["state"], "applied"
        )
        self.assertEqual(Path(p["target"]).read_text(), p["content"])
        self.assertEqual(len(list(Path(p["target"]).parent.iterdir())), 1)

    def test_existing_file_and_expiry(self):
        p = workflows.preview(self.s, "Atlas")
        path = Path(p["target"])
        workflows.require_private_directory(path.parent)
        path.write_text("original")
        self.assertEqual(
            workflows.approve(self.s, p["id"], p["digest"])["state"], "conflict"
        )
        self.assertEqual(path.read_text(), "original")
        p = workflows.preview(self.s, "Atlas")
        with (
            patch.object(workflows.time, "time", return_value=p["expires"] + 2),
            self.assertRaises(ValueError),
        ):
            workflows.approve(self.s, p["id"], p["digest"])
