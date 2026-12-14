"""Native journey: recall a meeting decision, inspect it in time order, prepare a cited follow-up.

Uses a synthetic meeting folder (no microphone is opened) and an isolated workspace.
"""
import json
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from taset_neo import meeting
from taset_neo.desktop import Window, apply_theme
from taset_neo.store import Store


def wait_for(test, what="state"):
    until = time.monotonic() + 15
    while not test():
        if time.monotonic() >= until:
            raise AssertionError(f"Window did not reach: {what}")
        QTest.qWait(20)


def fixture(folder: Path, start: str):
    folder.mkdir()
    (folder / "session.json").write_text(json.dumps({"format": 1, "app": "Synthetic Call", "id": "journey"}))
    events = [{"type": "screen", "text": "Budget review agenda", "captured_at": start},
              {"type": "finished", "started_at": start, "ended_at": start, "duration_ms": 20000, "reason": "seconds",
               "error": None, "tracks": {"system": {"samples": 16000, "offset_ms": 500, "gap_filled_ms": 0},
                                         "microphone": {"samples": 16000, "offset_ms": 1000, "gap_filled_ms": 1500}}}]
    (folder / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
    for name in ("system", "microphone"):
        (folder / (name + ".wav")).write_bytes(b"synthetic" * 20)


def decode(path):
    text = {"system": "We decided to ship the budget on Friday. Thanks everyone for joining.",
            "microphone": "I will send the budget notes tomorrow."}[path.stem]
    return {"spans": [{"text": text, "start_ms": 250, "end_ms": 900}]}


def run(shots=None):
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    with tempfile.TemporaryDirectory() as home:
        store = Store(home, "journey")
        window = Window(home, "journey", store)
        window.resize(1180, 780)
        window.show()
        try:
            def shot(name):
                if shots:
                    QTest.qWait(80)
                    window.grab().save(str(Path(shots) / f"{name}.png"))

            page = window.timeline
            # Empty workspace: honest empty state with real capture actions available.
            window.go("timeline")
            # Pages read in the background (the window never blocks), so wait for each answer.
            wait_for(lambda: page.timeline_stack.currentIndex() == 1 and "Nothing recorded yet" in page.empty.title.text(),
                     "empty state")
            assert "Nothing recorded yet" in page.empty.title.text()
            shot("01-timeline-empty")

            start = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0).isoformat()
            fixture(Path(home) / "meeting", start)
            meeting.index(store, Path(home) / "meeting", decode)
            window.refresh()
            page.show_day(start[:10])
            wait_for(lambda: len(page.events) == 3, "three timeline rows")
            assert [e["channel"] for e in page.events] == ["screen", "system", "microphone"]
            assert page.list.currentRow() == 0
            assert "Budget review agenda" in page.evidence.text.toPlainText()
            assert page.near.count() == 2, "nearby evidence from the same meeting"
            shot("02-timeline")

            # Exact citation drilldown from a neighbour, and the filtered view.
            page.near.setCurrentRow(0)
            assert page.list.currentRow() == 1
            assert page.evidence.evidence["citation"] == page.events[1]["citation"]
            page.channel.setCurrentIndex(2)
            wait_for(lambda: [e["channel"] for e in page.events] == ["microphone"], "filtered view")
            page.channel.setCurrentIndex(0)
            wait_for(lambda: len(page.events) == 3, "all three rows again")

            # Recap
            page.tabs.setCurrentIndex(page.RECAP)
            wait_for(lambda: not page.recap_dirty and page.recap_stack.currentIndex() == 0, "recap")
            sentences = [r["sentence"] for r in page.recap_rows]
            assert "We decided to ship the budget on Friday." in sentences
            assert not any("Thanks" in s for s in sentences)
            page.recap_list.setCurrentRow(0)
            assert page.recap_evidence.evidence["text"].startswith("We decided")
            shot("03-recap")

            # Prepared follow-up needs approval before anything is written.
            page.prepare.click()
            detail = window.review.detail
            wait_for(lambda: detail.data and detail.data.get("state") == "ready", "draft ready")
            target = Path(detail.data["target"])
            assert not target.exists() and not detail.approve.isEnabled()
            assert "We decided to ship the budget on Friday." in detail.data["content"]
            shot("04-followup-in-review")
            detail.read_check.click()
            detail.approve.click()
            wait_for(lambda: detail.data.get("state") == "applied", "applied")
            assert "[" in target.read_text(encoding="utf-8")

            # Capture health shows the real warning from the recorder metadata.
            window.go("timeline")
            page.tabs.setCurrentIndex(page.HEALTH)
            wait_for(lambda: len(page.health_records) == 1, "health record")
            record = page.health_records[0]
            assert record["state"] == "attention" and any("1.50 s" in w for w in record["warnings"])
            assert "filled with silence" in page.health_detail.toPlainText()
            shot("05-capture-health")

            # Search scoped to one channel, then show that result in the timeline.
            window.go("memory")
            window.memory.query.setText("budget")
            window.memory.scope.setCurrentIndex(window.memory.scope.findData("microphone"))
            window.memory.go.click()
            assert [h["channel"] for h in window.memory.hits] == ["microphone"]
            window.memory.evidence.in_timeline.click()
            assert window.nav.currentRow() == window.PAGES.index("timeline")
            wait_for(lambda: page.events and page.list.currentRow() >= 0
                     and page.events[page.list.currentRow()]["citation"] == window.memory.hits[0]["citation"],
                     "the search result selected in its day")
            assert page.evidence.evidence["citation"] == window.memory.hits[0]["citation"]
            shot("06-search-to-timeline")

            # An empty day reports why and offers the nearest day with evidence.
            page.tabs.setCurrentIndex(page.TIMELINE)
            page.show_day("2001-01-01")
            wait_for(lambda: page.timeline_stack.currentIndex() == 1
                     and "No dated evidence" in page.empty.title.text(), "empty day")
            print("timeline journey passed")
        finally:
            wait_for(lambda: not window.jobs and not window._reads, "background work to finish")
            window.close()


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else None)
    print("Native timeline, citation drilldown, recap, approval-gated follow-up and capture health passed.")
