import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from taset_neo import workflows, compensation, delivery
from taset_neo.store import Store


class Review(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.s = Store(root.name, "test")
        self.addCleanup(self.s.db.close)
        self.s.ingest(
            "Release", [{"text": "Tuesday release", "locator": "line 1"}], "abc"
        )

    def test_edit_stale_approval_and_local_withdraw(self):
        p = workflows.preview(self.s, "release")
        edited = workflows.edit_preview(
            self.s, p["id"], p["digest"], "Revised release note"
        )
        with self.assertRaises(ValueError):
            workflows.approve(self.s, p["id"], p["digest"])
        workflows.approve(self.s, p["id"], edited["digest"])
        undo = compensation.preview(self.s, p["id"])
        self.assertTrue(Path(undo["source"]).exists())
        self.assertFalse(Path(undo["target"]).exists())
        self.assertEqual(
            workflows.approve(self.s, undo["id"], undo["digest"])["state"], "applied"
        )
        self.assertEqual(Path(undo["target"]).read_text(), "Revised release note")
        self.assertFalse(Path(undo["source"]).exists())

    def test_revision_change_blocks_local_withdrawal(self):
        p = workflows.preview(self.s, "release")
        workflows.approve(self.s, p["id"], p["digest"])
        undo = compensation.preview(self.s, p["id"])
        Path(p["target"]).write_text("Human edit")
        self.assertEqual(
            workflows.approve(self.s, undo["id"], undo["digest"])["state"], "stale"
        )
        self.assertEqual(Path(p["target"]).read_text(), "Human edit")

    @patch("taset_neo.delivery.request")
    def test_remote_withdrawal_is_conditional(self, network):
        delivery.set_collection(self.s, "https://example.invalid/review/")
        p = workflows.preview(self.s, "release", destination="webdav")
        network.return_value = (201, b"", None)
        workflows.approve(self.s, p["id"], p["digest"])
        network.return_value = (200, p["content"].encode(), '"revision-1"')
        undo = delivery.preview_withdrawal(self.s, p["id"])
        self.assertEqual([c.args[0] for c in network.call_args_list], ["PUT", "GET"])
        network.return_value = (412, b"", None)
        self.assertEqual(
            workflows.approve(self.s, undo["id"], undo["digest"])["state"], "conflict"
        )
        self.assertEqual(
            network.call_args.kwargs["headers"], {"If-Match": '"revision-1"'}
        )

    def test_notification_delivery_budget(self):
        self.s.setting_set("notices", "on")
        candidates = [{"family": "a"}, {"family": "b"}]
        with patch.object(workflows, "suggestions", return_value=candidates):
            self.assertEqual(workflows.notification(self.s), candidates[0])
            self.assertIsNone(workflows.notification(self.s))
            self.s.setting_set("notice_last", "0")
            self.assertEqual(workflows.notification(self.s), candidates[1])
