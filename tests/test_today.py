import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from taset_neo import activity, today
from taset_neo.activity import ActivitySession, Reading
from taset_neo.store import Store


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class Script:
    name, method, max_backoff = "fake", "fake-method", 1

    def __init__(self, items):
        self.items = list(items)

    def sample(self, allowed, excluded=frozenset()):
        return self.items.pop(0) if self.items else activity.NOT_FOCUSED


class TodayTests(unittest.TestCase):
    def test_time_by_app_caps_idle_gaps(self):
        events = [{"channel": "screen", "application": "com.apple.Safari", "at": 0},
                  {"channel": "screen", "application": "com.microsoft.VSCode", "at": 60},
                  {"channel": "screen", "application": "com.apple.Safari", "at": 3600}]
        apps = today.time_by_app(events, now=3620)
        self.assertEqual(apps, [{"app": "VS Code", "seconds": 300}, {"app": "Safari", "seconds": 80}])
        from taset_neo.activity import app_label
        self.assertEqual(app_label("com.tinyspeck.slackmacgap"), "Slack")
        self.assertEqual(app_label("com.example.widgets.Tool"), "Tool")
        self.assertEqual(today.duration(3900), "1 h 05 min")
        self.assertEqual(today.duration(600), "10 min")

    def test_one_reading_split_into_paragraphs_counts_once(self):
        from taset_neo import timeline
        home = tempfile.mkdtemp()
        store = Store(Path(home), "w")
        self.addCleanup(store.db.close)
        lines = [{"text": t, "bounds": [0.05, y, 0.5, 0.02]} for t, y in
                 (("Back", 0.1), ("Ship Atlas on March 12 after legal review", 0.3), ("Share", 0.6))]
        items = [Reading("com.apple.Notes", "Plan", "2026-11-25T09:00:00.000Z", "\n".join(x["text"] for x in lines),
                         lines, "fake"),
                 Reading("com.apple.Notes", "Plan", "2026-11-25T09:00:30.000Z", "Second look at the plan", None, "fake")]
        clock = Clock()
        s = ActivitySession(store, activity.ALL, 100, 10, Script(items), clock=clock, sleep=clock.sleep)
        s.grant(s.scope_text())
        s.run()
        start = datetime.fromisoformat("2026-11-25T08:00:00+00:00").timestamp()
        got = timeline.readings(store, start, start + 7200)
        self.assertEqual([3, 1], [r["excerpts"] for r in got])
        self.assertEqual(("com.apple.Notes", "Plan"), (got[0]["application"], got[0]["window"]))
        citation, text = timeline.reading_text(store, got[0]["source"])
        self.assertEqual("Ship Atlas on March 12 after legal review", text)
        self.assertTrue(citation.startswith(got[0]["source"]))
        self.assertEqual([{"app": "Notes", "seconds": 40}], today.time_by_app(got, now=start + 3640))

    def test_summary_from_recorded_day(self):
        home = tempfile.mkdtemp()
        store = Store(Path(home), "w")
        self.addCleanup(store.db.close)
        now = datetime.now().astimezone()
        stamps = [now.replace(hour=9, minute=m, second=0, microsecond=0) for m in (0, 2, 4)]
        items = [Reading("com.apple.Safari", "Plan", activity.iso(stamps[0]), "We decided to ship Atlas on March 12.",
                         None, "fake", "https://docs.example.com/atlas"),
                 Reading("com.apple.Notes", "Todo", activity.iso(stamps[1]), "I will send the pricing deck to Priya.",
                         None, "fake"),
                 Reading("com.apple.Safari", "Plan", activity.iso(stamps[2]), "Open question: who signs off legal?",
                         None, "fake", "https://docs.example.com/atlas")]
        clock = Clock()
        s = ActivitySession(store, activity.ALL, 100, 10, Script(items), clock=clock, sleep=clock.sleep)
        s.grant(s.scope_text())
        s.run()
        result = today.summary(store, date.today().isoformat(), now=stamps[2].timestamp() + 60, runs=1, suggestions=2)
        self.assertEqual(result["readings"], 3)
        self.assertEqual([a["app"] for a in result["apps"]], ["Safari", "Notes"])
        self.assertEqual(result["sites"], [{"site": "docs.example.com", "readings": 2}])
        self.assertEqual(result["waiting"], 3)
        self.assertEqual((3, {"screen": 3}), (result["screen_readings"], result["channels"]))
        self.assertEqual([], result["recap"])  # words on screen are not taken as the person's own commitments
        self.assertEqual(result["sources"]["shared"], 0)


if __name__ == "__main__":
    unittest.main()
