import tempfile
import unittest
from unittest.mock import patch

from taset_neo import delivery, workflows
from taset_neo.store import Store


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s = Store(tmp.name, "synthetic")
        self.addCleanup(self.s.db.close)
        self.s.ingest(
            "Fixture", [{"text": "amber ledger", "locator": "line 1"}], "fixture"
        )
        delivery.set_collection(self.s, "https://example.invalid/review/")

    def plan(self):
        return workflows.preview(self.s, "amber", destination="webdav")

    @patch("taset_neo.delivery.request")
    def test_ambiguous_put_only_reads_on_recovery(self, network):
        p = self.plan()
        network.assert_not_called()
        network.side_effect = [TimeoutError(), (200, p["content"].encode(), None)]
        self.assertEqual(
            workflows.approve(self.s, p["id"], p["digest"])["state"], "uncertain"
        )
        self.assertEqual(workflows.recover(self.s)[0]["state"], "applied")
        workflows.approve(self.s, p["id"], p["digest"])
        self.assertEqual(
            [call.args[0] for call in network.call_args_list], ["PUT", "GET"]
        )
        self.assertEqual(network.call_args_list[0].args[3]["If-None-Match"], "*")

    @patch("taset_neo.delivery.request")
    def test_destination_change_invalidates_approval(self, network):
        p = self.plan()
        delivery.set_collection(self.s, "https://example.invalid/other/")
        self.assertEqual(
            workflows.approve(self.s, p["id"], p["digest"])["state"], "stale"
        )
        network.assert_not_called()

    @patch("taset_neo.delivery.request")
    def test_concurrent_draft_edit_between_approval_and_dispatch(self, network):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        plan = self.plan()
        accepted, resume = Event(), Event()
        dispatch = workflows.finish

        def pause_before_dispatch(store, run):
            accepted.set()
            if not resume.wait(10):
                raise AssertionError("editor did not finish")
            return dispatch(store, run)

        def approve_in_another_connection():
            worker = Store(self.s.directory.parent, self.s.directory.name)
            try:
                return workflows.approve(worker, plan["id"], plan["digest"])
            finally:
                worker.db.close()

        with (
            patch.object(workflows, "finish", pause_before_dispatch),
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            job = pool.submit(approve_in_another_connection)
            try:
                self.assertTrue(accepted.wait(10))
                edited = workflows.edit_preview(
                    self.s, plan["id"], plan["digest"], "human revision"
                )
            finally:
                resume.set()
            self.assertEqual(job.result(timeout=10)["state"], "ready")
        network.assert_not_called()
        with self.assertRaises(ValueError):
            workflows.approve(self.s, plan["id"], plan["digest"])
        network.return_value = (201, b"", None)
        self.assertEqual(
            workflows.approve(self.s, plan["id"], edited["digest"])["state"], "applied"
        )
        network.assert_called_once()
        self.assertEqual(network.call_args.args[2], b"human revision")
