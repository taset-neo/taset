import tempfile
import unittest
from datetime import timezone
from pathlib import Path

from taset_neo import meeting, recap, workflows
from taset_neo.store import Store
from test_timeline import make_meeting

UTC = timezone.utc
SPEECH = {
    "system": "We decided to ship the budget on Friday. Thanks everyone for joining today.",
    "microphone": "I will send the budget notes tomorrow. Is the vendor contract still blocked?",
}


def decode(path):
    return {"spans": [{"text": SPEECH[path.stem], "start_ms": 250}]}


class Recap(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "home", "t")
        self.addCleanup(self.store.db.close)

    def meeting(self):
        make_meeting(self.root / "m1")
        meeting.index(self.store, self.root / "m1", decode)

    def test_empty_day_says_so_and_names_why(self):
        r = recap.recap(self.store, "2026-11-25", tz=UTC)
        self.assertEqual("empty", r["status"])
        self.assertIn("No dated evidence", r["message"])
        self.store.ingest("note", [{"text": "no time here", "locator": "n"}], "n", False, "note")
        self.store.setting_set("capture", "off")
        r = recap.recap(self.store, "2026-11-25", tz=UTC)
        joined = " ".join(r["notes"])
        self.assertIn("no recorded time", joined)
        self.assertIn("paused", joined)
        with self.assertRaises(ValueError):
            recap.prepare(self.store, "2026-11-25", tz=UTC)

    def test_sentences_are_grounded_and_classified(self):
        self.meeting()
        r = recap.recap(self.store, "2026-11-25", tz=UTC)
        self.assertEqual("ok", r["status"])
        sections = {s["key"]: s["items"] for s in r["sections"]}
        self.assertEqual(["We decided to ship the budget on Friday."], [i["sentence"] for i in sections["decisions"]])
        self.assertEqual("Meeting output", sections["decisions"][0]["channel_label"])
        self.assertEqual(["I will send the budget notes tomorrow."], [i["sentence"] for i in sections["actions"]])
        self.assertEqual(["Is the vendor contract still blocked?"], [i["sentence"] for i in sections["questions"]])
        for section in sections.values():
            for item in section:
                self.assertIn(item["sentence"], self.store.evidence(item["citation"])["text"])
        pleasantry = "Thanks everyone for joining today."
        self.assertNotIn(pleasantry, str(r["sections"]))

    def test_questions_about_approvals_are_not_decisions(self):
        self.store.ingest("fixture", [{"text": "Was the proposal approved? We will decide next month.",
                                       "locator": "screen", "captured_at": "2026-11-25T12:00:00Z"}], "fixture")
        result = recap.recap(self.store, "2026-11-25", tz=UTC)
        parts = {s["key"]: s["items"] for s in result["sections"]}
        self.assertNotIn("decisions", parts)
        self.assertEqual("Was the proposal approved?", parts["questions"][0]["sentence"])
        self.assertEqual("We will decide next month.", parts["actions"][0]["sentence"])

    def test_quiet_day_is_not_padded(self):
        self.store.ingest("call", [{"text": "Lunch menu soup salad", "captured_at": "2026-11-25T12:00:00+00:00",
                                    "locator": "p", "channel": "system"}], "p", False, "text")
        r = recap.recap(self.store, "2026-11-25", tz=UTC)
        self.assertEqual(("quiet", []), (r["status"], r["sections"]))
        self.assertIn("none states a decision", r["message"])

    def test_words_on_screen_are_not_taken_as_the_persons_commitments(self):
        self.store.ingest("Activity · Claude", [{"text": "Next I'll run a real Claude session.",
                                                 "captured_at": "2026-11-25T12:00:00+00:00", "locator": "p",
                                                 "channel": "screen"}], "activity:x:1", False, "window")
        r = recap.recap(self.store, "2026-11-25", tz=UTC)
        self.assertEqual(("empty", []), (r["status"], r["sections"]))
        self.assertIn("Only screen readings", r["message"])
        self.assertIn("1 screen reading is not used", " ".join(r["notes"]))

    def test_agent_recap_sees_only_shared_sources_and_no_capture_notes(self):
        self.meeting()
        self.assertEqual("empty", recap.recap(self.store, "2026-11-25", agent=True, tz=UTC)["status"])
        sid = next(s["id"] for s in self.store.sources() if s["name"].endswith("system"))
        self.store.revise(sid, 1, agent=True)
        r = recap.recap(self.store, "2026-11-25", agent=True, tz=UTC)
        self.assertEqual(["decisions"], [s["key"] for s in r["sections"]])
        self.assertEqual([], r["notes"])

    def test_draft_needs_approval_cites_and_expires_with_evidence(self):
        self.meeting()
        run = recap.prepare(self.store, "2026-11-25", tz=UTC)
        self.assertEqual("ready", run["state"])
        self.assertFalse(Path(run["target"]).exists())
        self.assertIn("We decided to ship the budget on Friday.", run["content"])
        self.assertTrue(run["citations"])
        for ref in run["citations"]:
            self.assertIn(ref, run["content"])
        self.assertEqual({"assembled cited sentences"}, {s["result"] for s in run["preparation"]})
        sid = next(s["id"] for s in self.store.sources() if s["name"].endswith("system"))
        self.store.delete(sid)
        with self.assertRaises(ValueError):
            workflows.approve(self.store, run["id"], run["digest"])
        self.assertFalse(Path(run["target"]).exists())

    def test_capture_problems_travel_into_the_draft(self):
        self.meeting()
        log = self.root / "m1" / "events.jsonl"
        log.write_text(log.read_text() + '\n{"type":"fin')
        run = recap.prepare(self.store, "2026-11-25", tz=UTC)
        self.assertIn("## Evidence notes", run["content"])
        self.assertIn("interrupted", run["content"])

    def test_agents_cannot_stage_material(self):
        with self.assertRaises(ValueError):
            workflows.preview(self.store, "x", agent=True, material=("b", [], []))


if __name__ == "__main__":
    unittest.main()
