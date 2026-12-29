import json
import sys
import tempfile
import unittest
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from taset_neo import meeting, timeline
from taset_neo.store import Store

IST = timezone(timedelta(hours=5, minutes=30))
START = "2026-11-25T20:00:00+00:00"  # 01:30 on the 26th in IST


def make_meeting(folder, meeting_id="m1", start=START, extra=()):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "session.json").write_text(json.dumps({"format": 1, "app": "Fixture Call", "id": meeting_id}))
    events = [
        {"type": "screen", "text": "Budget review agenda", "captured_at": start},
        *extra,
        {"type": "finished", "started_at": start, "tracks": {
            "system": {"samples": 16000, "offset_ms": 500},
            "microphone": {"samples": 16000, "offset_ms": 1000}}},
    ]
    (folder / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
    for name in ("system", "microphone"):
        (folder / (name + ".wav")).write_bytes(b"fixture" * 10)


def decode(path):
    words = {"system": "We decided to ship the budget on Friday",
             "microphone": "I will send the budget notes"}[path.stem]
    return {"spans": [{"text": words, "start_ms": 250, "end_ms": 800}]}


class Timeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "home", "t")
        self.addCleanup(self.store.db.close)
        make_meeting(self.root / "m1")
        self.result = meeting.index(self.store, self.root / "m1", decode)

    def test_order_channels_and_local_day(self):
        view = timeline.day(self.store, "2026-11-26", tz=IST)
        self.assertEqual(["screen", "system", "microphone"], [e["channel"] for e in view["events"]])
        self.assertEqual("+0530", view["utc_offset"])
        self.assertTrue(view["events"][0]["time"].startswith("2026-11-26T01:30:00+05:30"))
        self.assertEqual("Fixture Call", view["events"][1]["application"])
        self.assertEqual(["Screen", "Meeting output", "Your microphone"], [e["channel_label"] for e in view["events"]])
        self.assertEqual({"screen": 1, "system": 1, "microphone": 1}, view["channels"])
        self.assertEqual("m1", view["meetings"][0]["meeting_id"])
        self.assertEqual([], timeline.day(self.store, "2026-11-25", tz=IST)["events"])
        utc = timeline.day(self.store, "2026-11-25", tz=timezone.utc)
        self.assertEqual(3, len(utc["events"]))

    def test_every_row_opens_its_exact_citation(self):
        for row in timeline.day(self.store, "2026-11-25", tz=timezone.utc)["events"]:
            ev = self.store.evidence(row["citation"])
            self.assertTrue(ev["text"].startswith(row["excerpt"].rstrip("…")))
            self.assertEqual(row["source"], ev["source"])

    def test_days_counts_and_undated_sources(self):
        self.store.ingest("note", [{"text": "no time", "locator": "n"}], "note-1", False, "note")
        self.assertEqual([{"day": "2026-11-26", "events": 3}], timeline.days(self.store, tz=IST))
        self.assertEqual(1, timeline.day(self.store, "2026-11-26", tz=IST)["undated_sources"])

    def test_day_list_matches_a_row_by_row_count_in_every_zone(self):
        spans = lambda at, **more: [{"text": f"note {at}", "locator": "n", "recorded_at": at, **more}]  # noqa: E731
        moments = ["2026-11-24T18:29:59Z", "2026-11-24T18:30:00Z", "2026-11-24T23:59:59.9Z", "2026-11-25T00:00:00Z",
                   "2026-03-08T09:59:59Z", "2026-03-08T10:00:00Z", "1969-12-31T23:50:00Z", "2026-11-25T18:14:59Z"]
        for n, at in enumerate(moments):
            self.store.ingest(f"n{n}", spans(at), f"n{n}", n % 2 == 0, "note")
        self.store.ingest("task", spans(moments[0], task="ship"), "task", True, "note")
        self.store.ingest("gone", spans(moments[0], expires=1.0), "gone", True, "note")
        rows = self.store.db.execute("""SELECT e.at, s.agent, a.task, a.expires FROM event_time e JOIN span p ON p.id=e.span
            JOIN source s ON s.id=p.source LEFT JOIN applicability a ON a.span=p.id""").fetchall()
        for tz in (IST, timezone.utc, timezone(timedelta(hours=5, minutes=45)), timezone(-timedelta(hours=9, minutes=30)),
                   *([] if sys.platform == "win32" else [ZoneInfo("America/Los_Angeles")])):  # Windows has no zone data
            for agent in (False, True):
                expected = Counter(datetime.fromtimestamp(r["at"], tz).date().isoformat() for r in rows
                                   if not r["task"] and not r["expires"] and (r["agent"] or not agent))
                self.assertEqual(dict(expected), {d["day"]: d["events"] for d in timeline.days(self.store, agent=agent, tz=tz)})

    def test_channel_filter_and_truncation(self):
        only = timeline.day(self.store, "2026-11-25", tz=timezone.utc, channels={"microphone"})
        self.assertEqual(["microphone"], [e["channel"] for e in only["events"]])
        cut = timeline.day(self.store, "2026-11-25", tz=timezone.utc, limit=2)
        self.assertTrue(cut["truncated"])
        self.assertEqual(2, len(cut["events"]))

    def test_agent_view_is_limited_to_shared_sources(self):
        self.assertEqual([], timeline.day(self.store, "2026-11-25", agent=True, tz=timezone.utc)["events"])
        self.assertEqual([], timeline.days(self.store, agent=True, tz=timezone.utc))
        sid = next(s["id"] for s in self.store.sources() if s["name"].endswith("system"))
        self.store.revise(sid, 1, agent=True)
        shared = timeline.day(self.store, "2026-11-25", agent=True, tz=timezone.utc)
        self.assertEqual(["system"], [e["channel"] for e in shared["events"]])
        self.assertEqual(0, shared["undated_sources"])

    def test_around_stays_inside_the_meeting_and_window(self):
        make_meeting(self.root / "m2", "m2", "2026-11-25T20:00:30+00:00")
        meeting.index(self.store, self.root / "m2", decode)
        first = timeline.day(self.store, "2026-11-25", tz=timezone.utc)["events"][0]
        near = timeline.around(self.store, first["citation"], 5, tz=timezone.utc)
        self.assertEqual({"m1"}, {e["meeting_id"] for e in near["events"]})
        self.assertEqual(1, sum(e["current"] for e in near["events"]))
        self.assertEqual(3, len(near["events"]))
        tight = timeline.around(self.store, first["citation"], 1, tz=timezone.utc)
        self.assertEqual(["screen", "system"], [e["channel"] for e in tight["events"]])
        note = self.store.ingest("note", [{"text": "undated", "locator": "n"}], "n", False, "note")
        with self.assertRaisesRegex(ValueError, "no recorded time"):
            timeline.around(self.store, note["source"] + ".1.1")

    def test_edited_or_deleted_rows_leave_the_timeline(self):
        sid = next(s["id"] for s in self.store.sources() if s["name"].endswith("microphone"))
        self.store.delete(sid)
        channels = [e["channel"] for e in timeline.day(self.store, "2026-11-25", tz=timezone.utc)["events"]]
        self.assertEqual(["screen", "system"], channels)

    def test_scan_limit_is_reported_even_when_channel_filter_has_no_match(self):
        from unittest.mock import patch
        with patch.object(timeline, "ROW_CAP", 2):
            partial = timeline.day(self.store, "2026-11-25", tz=timezone.utc, limit=2,
                                   channels={"microphone"})
        self.assertTrue(partial["truncated"])

    def test_validation(self):
        for bad in ("2026-13-01", "yesterday", None):
            with self.assertRaises(ValueError):
                timeline.day_bounds(bad)
        with self.assertRaises(ValueError):
            timeline.around(self.store, "x.1.1", 0)


if __name__ == "__main__":
    unittest.main()
