import tempfile
import unittest
from pathlib import Path

from taset_neo import console, guide, recorder
from taset_neo.store import Store


class GuideTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name), "w")
        self.addCleanup(self.store.db.close)

    def test_it_says_what_is_true_now_and_the_one_next_step(self):
        first = guide.guide(self.store)
        self.assertFalse(first["now"]["recording_turned_on"])
        self.assertIn("Recording is off", first["next_step"])
        self.assertIn("asks first", first["next_step"])
        self.assertEqual(sorted(guide.TOPICS), first["topics"])
        recorder.configure(self.store, on=True, consent=recorder.scope_text(self.store))
        self.assertIn("not running", guide.guide(self.store)["next_step"])
        rec = recorder.Recorder(self.tmp.name, "w", permitted=lambda: False,
                                store_factory=lambda: Store(Path(self.tmp.name), "w"), sleep=lambda s: None)
        rec.publish({"state": "no_permission"})
        self.assertIn("/permissions", guide.guide(self.store)["next_step"])
        rec.publish({"state": "recording"})
        self.assertIn("nothing is shared with agents", guide.guide(self.store)["next_step"])
        recorder.share(self.store, True, consent=recorder.SHARE_TEXT)
        self.assertIn("Everything is working", guide.guide(self.store)["next_step"])

    def test_the_agent_guides_and_never_decides_for_the_owner(self):
        answer = guide.guide(self.store, "reset")
        self.assertIn("Never run `taset reset`", answer["rules_for_you"])
        self.assertIn("types the word reset", answer["text"])
        self.assertIn("no topic called", guide.guide(self.store, "nonsense")["note"])

    def test_every_command_the_guide_names_exists_in_the_terminal(self):
        import re
        text = " ".join(guide.TOPICS.values()) + guide.RULES
        slash = set(re.findall(r"(?<![\w~./])/[a-z]+\b", text))  # /share, not the /cli in a folder path
        self.assertGreater(len(slash), 8)
        for command in slash:
            self.assertIn(command, console.HELP, command)
        from taset_neo.cli import parser
        known = parser()._subparsers._group_actions[0].choices
        for command in set(re.findall(r"`taset ([a-z-]+)", text)):
            self.assertIn(command, known, command)

    def test_it_holds_no_memory_content(self):
        self.store.ingest("Note", [{"text": "the secret launch codename is Heron", "locator": "line 1", "channel": "note"}],
                          "n1", True, "note")
        self.assertNotIn("Heron", str(guide.guide(self.store)))
        self.assertEqual(1, guide.guide(self.store)["now"]["items_shared_with_agents"])


if __name__ == "__main__":
    unittest.main()
