import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone

from taset_neo import patterns, workflows
from taset_neo.store import Store

A, B = "Ledger · Open items", "Ledger · Approvals"
START = datetime.now(timezone.utc) - timedelta(days=20)  # recent: older patterns are withheld as dormant


class ObservedTransitionsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(directory.name, "work")
        self.addCleanup(self.store.db.close)
        patterns.initialize(self.store)
        self.store.setting_set("learning", "on")

    def capture(self, session, day, titles=(A, B), app="Books", text="note"):
        spans = []
        for minute, title in enumerate(titles):
            at = f"{START + timedelta(days=day):%Y-%m-%d}T09:{minute:02d}:00Z"
            for line in (f"{text} {title}", "second line"):
                spans.append({"text": line, "locator": f"{at} · {title}", "captured_at": at,
                              "application": app})
        return self.store.ingest(f"Window session · {app}", spans, session, False, "window")

    def three_days(self):
        return [self.capture(f"s{day}", day)["source"] for day in (3, 5, 9)]

    def test_requires_three_sessions_on_three_days(self):
        self.capture("s1", 3)
        self.capture("s2", 3)  # second session, same day
        self.capture("s3", 5)
        self.assertEqual(patterns.suggestions(self.store), [])
        self.capture("s4", 9)
        [item] = patterns.suggestions(self.store)
        self.assertEqual(item["kind"], "observed_screen_transitions")
        self.assertEqual((item["observed_days"], item["distinct_sources"]), (3, 4))
        self.assertIn("Observed screen transitions", item["proposal"])
        self.assertIn("preparation brief help?", item["proposal"])
        for obs in item["observations"]:
            self.assertIn("Open items", self.store.evidence(obs["citation"])["locator"])
            self.assertIn("Approvals", self.store.evidence(obs["next_citation"])["locator"])

    def test_duplicates_inside_a_session_count_once(self):
        for day in (3, 5):
            self.capture(f"s{day}", day, (A, B, A, B, A, B))
        self.assertEqual(patterns.suggestions(self.store), [])
        self.capture("s9", 9, (A, B, A, B))
        items = patterns.suggestions(self.store)
        self.assertEqual(len(items), 2)  # Both A → B and B → A recurred.
        self.assertTrue(all(item["distinct_sources"] == 3 and item["observed_days"] == 3 for item in items))

    def test_negatives(self):
        self.capture("s1", 3, (A, A.upper(), A))                 # same title is not a transition
        self.capture("s2", 5, (B, A))                            # opposite order is another family
        self.capture("s3", 9, (A, B), app="Mail")                # other app is another family
        self.capture("s4", 11, (A, "Mail · Inbox", B))           # not consecutive
        self.assertEqual(patterns.suggestions(self.store), [])
        self.store.ingest("no app", [{"text": "x", "locator": f"2026-11-20T09:00:00Z · {A}",
                                      "captured_at": "2026-11-20T09:00:00Z"}], "z", False, "window")
        self.assertEqual(patterns.suggestions(self.store), [])

    def test_learning_is_opt_in(self):
        self.store.setting_set("learning", "off")
        self.three_days()
        self.store.setting_set("learning", "on")
        self.assertEqual(patterns.suggestions(self.store), [])   # nothing was indexed while off
        for day in (3, 5, 9):
            self.capture(f"t{day}", day)
        self.assertEqual(len(patterns.suggestions(self.store)), 1)
        self.store.setting_set("learning", "off")
        self.assertEqual(patterns.suggestions(self.store), [])

    def test_edits_and_deletes_update_evidence(self):
        a, b, c = self.three_days()
        [item] = patterns.suggestions(self.store)
        old = next(obs["citation"] for obs in item["observations"] if obs["citation"].startswith(a + "."))
        revision = self.store.ingest("Window session · Books", [{
            "text": "x", "locator": f"2026-11-03T09:00:00Z · {A}", "captured_at": "2026-11-03T09:00:00Z",
            "application": "Books"}], "s3", False, "window")
        self.assertEqual(revision["revision"], 2)
        self.assertEqual(patterns.suggestions(self.store), [])        # edited session lost its transition
        with self.assertRaises(ValueError):
            self.store.evidence(old)
        self.capture("s3", 3)                                          # restored as a new revision
        [item] = patterns.suggestions(self.store)
        self.store.revise(b, 1, ref=f"{b}.1.1", text="corrected")      # correction keeps indexing
        [item] = patterns.suggestions(self.store)
        for obs in item["observations"]:
            self.store.evidence(obs["citation"])
        self.store.delete(c)
        self.assertEqual(patterns.suggestions(self.store), [])

    def test_dismissal_and_review_reuse_existing_flow(self):
        self.three_days()
        [item] = patterns.suggestions(self.store)
        workflows.preview(self.store, item["query"], family=item["family"])
        with self.assertRaises(ValueError):
            workflows.preview(self.store, item["query"], agent=True, family=item["family"])
        self.store.db.execute("INSERT INTO muted VALUES(?,?)", (item["family"], time.time() + 60))
        self.assertEqual(patterns.suggestions(self.store), [])


if __name__ == "__main__":
    unittest.main()
