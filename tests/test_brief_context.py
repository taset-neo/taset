import tempfile
import unittest
from datetime import timezone, datetime, timedelta
from pathlib import Path

from taset_neo import activity, brief_context as bc
from taset_neo.activity import ActivitySession, Reading
from taset_neo.store import Store
from test_today import Clock, Script


class ParseWhen(unittest.TestCase):
    def test_relative_calendar_and_iso(self):
        now = datetime(2026, 11, 27, 15, 0).astimezone().timestamp()
        self.assertEqual(now, bc.parse_when("now", now))
        self.assertEqual(now - 900, bc.parse_when("15m ago", now))
        self.assertEqual(now - 3 * 3600, bc.parse_when("3 hours ago", now))
        self.assertEqual(datetime(2026, 11, 27).astimezone().timestamp(), bc.parse_when("today", now))
        self.assertEqual(datetime(2026, 11, 26).astimezone().timestamp(), bc.parse_when("yesterday", now))
        self.assertEqual(datetime(2026, 11, 20).astimezone().timestamp(), bc.parse_when("2026-11-20", now))
        with self.assertRaises(ValueError):
            bc.parse_when("soonish", now)

    def test_search_ranges_take_plain_days(self):
        now = datetime(2026, 11, 27, 15, 0).astimezone().timestamp()
        day = lambda d: datetime(2026, 11, d).astimezone().isoformat()  # noqa: E731
        self.assertEqual((day(20), day(21)), bc.parse_range("2026-11-20", "2026-11-20", now))
        self.assertEqual((day(26), day(27)), bc.parse_range("yesterday", "yesterday", now))
        self.assertEqual(("", ""), bc.parse_range("", "", now))
        self.assertEqual(now - 3600, datetime.fromisoformat(bc.parse_range("1h ago", "", now)[0]).timestamp())
        self.assertEqual("2026-11-20T10:00:00+00:00", datetime.fromisoformat(
            bc.parse_range("", "2026-11-20T10:00:00Z", now)[1]).astimezone(timezone.utc).isoformat())


class Summary(unittest.TestCase):
    def setUp(self):
        self.store = Store(Path(tempfile.mkdtemp()), "w")
        self.addCleanup(self.store.db.close)
        self.base = datetime.now().astimezone().replace(second=0, microsecond=0) - timedelta(minutes=20)
        items = []
        # Ten readings of one window (a long stretch), then a switch to Notes, then back to Safari.
        for i in range(10):
            items.append(Reading("com.apple.Safari", "Atlas plan", activity.iso(self.base + timedelta(seconds=10 * i)),
                                 f"Atlas plan draft line {i // 5}", None, "fake", "https://docs.example.com/a"))
        items.append(Reading("com.apple.Notes", "Todo", activity.iso(self.base + timedelta(minutes=3)),
                             "Send pricing deck to Priya", None, "fake"))
        items.append(Reading("com.apple.Safari", "Atlas plan", activity.iso(self.base + timedelta(minutes=4)),
                             "Atlas plan approved", None, "fake", "https://docs.example.com/a"))
        clock = Clock()
        s = ActivitySession(self.store, activity.ALL, 400, 10, Script(items), clock=clock, sleep=clock.sleep)
        s.grant(s.scope_text())
        s.run()

    def test_repeated_readings_roll_up_into_stretches(self):
        start = self.base.timestamp() - 1
        data = bc.summary(self.store, start, start + 3600, agent=False, now=start + 600)
        self.assertEqual(4, data["readings"])  # recording already skips identical repeats
        self.assertEqual(["Safari", "Notes", "Safari"], [s["app"] for s in data["stretches"]])
        first = data["stretches"][0]
        self.assertEqual(("Atlas plan", "docs.example.com"), (first["window"], first["site"]))
        self.assertEqual("Atlas plan draft line 1", first["excerpt"])  # latest distinct text
        self.assertEqual({"Safari", "Notes"}, {a["app"] for a in data["apps"]})
        text = bc.render(data)
        self.assertLess(len(text), 900, text)
        self.assertIn("Send pricing deck to Priya", text)

    def test_private_readings_stay_out_for_agents(self):
        start = self.base.timestamp() - 1
        self.assertEqual([], bc.summary(self.store, start, start + 3600, agent=True)["stretches"])

    def test_prefetch_answers_recent_questions_with_citations(self):
        now = (self.base + timedelta(minutes=5)).timestamp()
        block, read = bc.prefetch(self.store, "pricing deck", agent=False, now=now)
        self.assertIn("Send pricing deck to Priya", block)
        self.assertTrue(read["items"])
        self.assertTrue(all(f"[{i['citation']}]" in block for i in read["items"]))
        empty, nothing = bc.prefetch(self.store, "pricing deck", agent=True, now=now)
        self.assertIn("nothing recorded", empty)
        self.assertEqual([], nothing["items"])


class TokenBudget(unittest.TestCase):
    def test_a_busy_hour_costs_a_tenth_of_the_raw_timeline(self):
        import json
        from taset_neo import timeline
        store = Store(Path(tempfile.mkdtemp()), "w")
        self.addCleanup(store.db.close)
        start = datetime.now().astimezone().replace(second=0, microsecond=0) - timedelta(hours=2)
        items = []
        for block in range(6):
            for i in range(60):  # a new text every 10 seconds, the worst case for recording
                items.append(Reading(["com.apple.Safari", "com.microsoft.VSCode"][block % 2], f"Window {block}",
                                     activity.iso(start + timedelta(seconds=600 * block + 10 * i)),
                                     f"line {block}-{i} " + "review the Atlas pricing draft " * 4, None, "fake"))
        clock = Clock()
        s = ActivitySession(store, activity.ALL, 4000, 10, Script(items), clock=clock, sleep=clock.sleep)
        s.grant(s.scope_text())
        s.run()
        lo, hi = start.timestamp() - 1, start.timestamp() + 3700
        raw = timeline.entries(store, lo, hi, limit=500)[0]
        summary = bc.summary(store, lo, hi, agent=False, now=hi)
        self.assertEqual(360, summary["readings"])
        self.assertEqual(6, len(summary["stretches"]))
        self.assertLess(len(json.dumps(summary)) * 10, len(json.dumps(raw)))


if __name__ == "__main__":
    unittest.main()


def test_search_excerpt_is_cut_around_the_match_not_the_start():
    from taset_neo.brief_context import trim_around
    text = "Deploy succeeded. " * 40 + "deploy failed: ERR_MIGRATION_LOCK (migration 0042) rolled back. " + "Lunch. " * 40
    cut = trim_around(text, "What error did the deploy fail with? ERR_MIGRATION_LOCK 0042", 200)
    assert "ERR_MIGRATION_LOCK" in cut and "0042" in cut and len(cut) <= 202
    assert trim_around("short", "anything", 200) == "short"
    assert trim_around("a" * 500, "nothing here", 50).endswith("…")


def test_evidence_carries_local_time():
    from datetime import datetime, timezone
    from taset_neo.brief_context import compact_items
    utc = "2026-11-26T23:08:05.000Z"
    row = compact_items([{"citation": "s.1.1", "text": "x", "captured_at": utc}])[0]
    local = datetime(2026, 11, 26, 23, 8, 5, tzinfo=timezone.utc).astimezone()
    assert row["local_time"].startswith(f"{local:%a %d %b %Y %H:%M}")
    assert "local_time" not in compact_items([{"citation": "s.1.1", "text": "x"}])[0]
