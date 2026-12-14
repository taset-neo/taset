"""Native Timeline page: a day of evidence in order, a cited recap, and capture health."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QStackedWidget, QTabBar, QTextBrowser, QVBoxLayout,
                               QWidget)

from . import health, recap, timeline
from .desktop import (local_stamp, EmptyState, EvidenceView, Page, Split, button, card, card_item, card_list, chip, clip, explain,
                      font, heading, keys, section, text_label, KEY)

ALL = "All sources"
CHANNEL_CHOICES = ((ALL, None), ("Screen", "screen"), ("Your microphone", "microphone"), ("Meeting output", "system"))
STATE_TEXT = {"complete": ("Complete", "accent"), "attention": ("Needs a look", "warn"),
              "incomplete": ("Incomplete", "danger"), "missing": ("Original files missing", "danger"),
              "unreadable": ("Log unreadable", "danger"), "saved": ("Saved", "muted")}


def clock(stamp: str) -> str:
    return datetime.fromisoformat(stamp).strftime("%H:%M:%S")


def long_day(iso_day: str) -> str:
    try:
        return date.fromisoformat(iso_day).strftime("%a %d %b %Y")
    except ValueError:
        return iso_day


def duration(seconds) -> str:
    if not isinstance(seconds, (int, float)) or seconds < 0:
        return "unknown length"
    seconds = int(round(seconds))
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}" if seconds >= 3600 else f"{seconds // 60}:{seconds % 60:02d}"


def offset(seconds: float) -> str:
    return f"{'+' if seconds >= 0 else '−'}{abs(seconds):.1f} s"


class TimelinePage(Page):
    TIMELINE, RECAP, HEALTH = range(3)

    def __init__(self, window):
        super().__init__(window, "Timeline",
                         "What I saw and heard, in the order it happened. Open any line to see exactly where it came from.")
        self.day = date.today().isoformat()
        self.events: list[dict] = []
        self.recap_data = None
        self.recap_dirty = self.health_dirty = True
        self.health_records: list[dict] = []
        self.counts: dict[str, int] = {}
        self.has_sources = self.paused = False

        bar = QWidget()
        row = QHBoxLayout(bar)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.previous = button("‹", "quiet", lambda: self.step(-1), accessible="Previous day",
                               tip=f"Previous day ({keys('Ctrl+[')})")
        self.days = QComboBox()
        self.days.setAccessibleName("Day")
        self.days.setMinimumWidth(240)
        self.days.currentIndexChanged.connect(self._day_chosen)
        self.next = button("›", "quiet", lambda: self.step(1), accessible="Next day", tip=f"Next day ({keys('Ctrl+]')})")
        self.today = button("Today", None, lambda: self.show_day(date.today().isoformat()),
                            tip=f"Jump to today ({keys('Ctrl+Shift+T')})")
        for widget in (self.previous, self.days, self.next, self.today):
            row.addWidget(widget)
        row.addStretch(1)
        self.channel = QComboBox()
        self.channel.setAccessibleName("Show evidence from")
        for label, value in CHANNEL_CHOICES:
            self.channel.addItem(label, value)
        self.channel.currentIndexChanged.connect(lambda _i: self.reload())
        row.addWidget(self.channel)
        self.outer.addWidget(bar)

        self.tabs = QTabBar()
        self.tabs.setAccessibleName("Timeline views")
        self.tabs.setExpanding(False)
        for name in ("Timeline", "Recap", "Capture health"):
            self.tabs.addTab(name)
        self.tabs.currentChanged.connect(self._tab)
        self.outer.addWidget(self.tabs)

        self.stack = QStackedWidget()
        self.outer.addWidget(self.stack, 1)
        self.stack.addWidget(self._build_timeline())
        self.stack.addWidget(self._build_recap())
        self.stack.addWidget(self._build_health())

    # -- construction

    def _build_timeline(self):
        page = QStackedWidget()
        filled = QWidget()
        v = QVBoxLayout(filled)
        v.setContentsMargins(0, 4, 0, 0)
        v.setSpacing(8)
        self.summary = clip(text_label("", "Meta", 0.92, wrap=False))
        v.addWidget(self.summary)
        self.truncated = chip("This day has more evidence than is shown. Narrow it with the source menu.", "warn")
        v.addWidget(self.truncated)
        split = Split(860, (5, 6))
        self.list = card_list("Evidence in time order")
        self.list.currentRowChanged.connect(self._row)
        self.list.itemActivated.connect(lambda _i: self.evidence.text.setFocus())
        split.addWidget(self.list)
        holder = card()
        hv = QVBoxLayout(holder)
        hv.setContentsMargins(22, 18, 22, 16)
        self.evidence = EvidenceView(self.w, timeline_link=False)
        hv.addWidget(self.evidence, 1)
        self.near_title = section("Around this moment")
        hv.addWidget(self.near_title)
        self.near = card_list("Evidence recorded nearby")
        self.near.setMaximumHeight(190)
        self.evidence.text.setMinimumHeight(70)
        self.near.currentRowChanged.connect(self._near_row)
        hv.addWidget(self.near)
        split.addWidget(holder)
        split.setSizes([430, 520])
        v.addWidget(split, 1)
        page.addWidget(filled)
        self.empty = EmptyState("", "", mira=96)
        page.addWidget(self.empty)
        self.timeline_stack = page
        return page

    def _build_recap(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 4, 0, 0)
        v.setSpacing(8)
        head = QHBoxLayout()
        self.recap_summary = clip(text_label("", "Meta", 0.92, wrap=False))
        head.addWidget(self.recap_summary, 1)
        self.prepare = button("Prepare follow-up draft", "primary", self.prepare_followup,
                              tip="Stage a cited follow-up in Review. Nothing is written until you approve it.")
        head.addWidget(self.prepare)
        v.addLayout(head)
        self.recap_stack = QStackedWidget()
        split = Split(860, (5, 6))
        self.recap_list = card_list("Decisions, commitments and open questions")
        self.recap_list.currentRowChanged.connect(self._recap_row)
        split.addWidget(self.recap_list)
        holder = card()
        hv = QVBoxLayout(holder)
        hv.setContentsMargins(22, 18, 22, 16)
        self.recap_evidence = EvidenceView(self.w, timeline_link=False)
        hv.addWidget(self.recap_evidence, 1)
        split.addWidget(holder)
        split.setSizes([430, 520])
        self.recap_stack.addWidget(split)
        self.recap_empty = EmptyState("", "", mira=96)
        self.recap_stack.addWidget(self.recap_empty)
        v.addWidget(self.recap_stack, 1)
        self.recap_notes = text_label("", "Meta", 0.9)
        v.addWidget(self.recap_notes)
        return page

    def _build_health(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 4, 0, 0)
        v.setSpacing(8)
        self.health_summary = clip(text_label("", "Meta", 0.92, wrap=False))
        v.addWidget(self.health_summary)
        self.health_stack = QStackedWidget()
        split = Split(860, (4, 5))
        self.health_list = card_list("Recorded sessions")
        self.health_list.currentRowChanged.connect(self._health_row)
        split.addWidget(self.health_list)
        holder = card()
        hv = QVBoxLayout(holder)
        hv.setContentsMargins(22, 18, 22, 16)
        self.health_title = heading("", 2)
        hv.addWidget(self.health_title)
        self.health_chips = QHBoxLayout()
        hv.addLayout(self.health_chips)
        self.health_detail = QTextBrowser()
        self.health_detail.setObjectName("Evidence")
        self.health_detail.setAccessibleName("Capture details")
        self.health_detail.setFont(font(1.0))
        hv.addWidget(self.health_detail, 1)
        self.open_folder = button("Open recording folder", None, self.open_recording_folder)
        hv.addWidget(self.open_folder)
        split.addWidget(holder)
        split.setSizes([380, 520])
        self.health_stack.addWidget(split)
        self.health_empty = EmptyState("", "", mira=96)
        self.health_stack.addWidget(self.health_empty)
        v.addWidget(self.health_stack, 1)
        return page

    # -- state

    def update_state(self, state):
        self.has_sources = bool(state.get("sources"))
        self.paused = state.get("capture", "on") != "on"
        # Counting every day reads all of memory (seconds when it is large), so it runs on a worker.
        self.w.background("timeline-days", lambda store, _p: timeline.days(store), self._show_days)

    def _show_days(self, found):
        previous = self.day
        self.counts = {d["day"]: d["events"] for d in found}
        today = date.today().isoformat()
        if today not in self.counts:
            found.insert(0, {"day": today, "events": 0})
        self.days.blockSignals(True)
        self.days.clear()
        for item in found:
            noun = "event" if item["events"] == 1 else "events"
            label = f"{long_day(item['day'])} · {item['events']} {noun}" if item["events"] else f"{long_day(item['day'])} · today"
            self.days.addItem(label, item["day"])
        if self.days.findData(previous) < 0:
            self.days.addItem(long_day(previous), previous)
        self.days.setCurrentIndex(self.days.findData(previous))
        self.days.blockSignals(False)
        self.recap_dirty = self.health_dirty = True
        self.reload()

    def show_day(self, day: str):
        index = self.days.findData(day)
        if index < 0:
            self.days.addItem(long_day(day), day)
            index = self.days.findData(day)
        self.days.setCurrentIndex(index)  # triggers _day_chosen

    def step(self, direction: int):
        self.w.go("timeline")
        target = (date.fromisoformat(self.day) + timedelta(days=direction)).isoformat()
        known = [self.days.itemData(i) for i in range(self.days.count())]
        # Move between days that have evidence; fall back to the plain calendar neighbour.
        ordered = sorted(d for d in known if d)
        later = [d for d in ordered if d > self.day] if direction > 0 else [d for d in ordered if d < self.day][::-1]
        self.show_day(later[0] if later else target)

    def _day_chosen(self, _index):
        day = self.days.currentData()
        if day:
            self.day = day
            self.recap_dirty = self.health_dirty = True
            self.reload()

    def _tab(self, index):
        self.stack.setCurrentIndex(index)
        self.reload()

    def reload(self):
        tab = self.tabs.currentIndex()
        if tab == self.TIMELINE:
            self.load_timeline()
        elif tab == self.RECAP and self.recap_dirty:
            self.load_recap()
        elif tab == self.HEALTH and self.health_dirty:
            self.load_health()

    def focus_list(self):
        (self.list if self.tabs.currentIndex() == self.TIMELINE else self.tabs).setFocus()

    # -- timeline

    def load_timeline(self):
        day, channel = self.day, self.channel.currentData()

        def work(store, _progress):
            view = timeline.day(store, day, channels={channel} if channel else None)
            if channel and not view["events"]:
                view["unfiltered_events"] = bool(timeline.day(store, day)["events"])
            return view

        self.w.background("timeline-day", work, lambda view: self._show_timeline(day, channel, view))

    def _show_timeline(self, day, channel, view):
        if (day, channel) != (self.day, self.channel.currentData()):
            return  # the person moved on; the newer request is already on its way
        self.events = view["events"]
        self.list.blockSignals(True)
        self.list.clear()
        from .activity import app_label
        for item in self.events:
            if item["channel"] == "screen":
                title = f"{clock(item['time'])}  ·  {app_label(item['application'])}"
                meta = item.get("window") or item["source"]
            else:
                title = f"{clock(item['time'])}  ·  {item['channel_label']}"
                meta = item["source"]
            meta = " · ".join(x for x in (meta, "edited" if (item["revision"] or 1) > 1 else "",
                                          "corrected by you" if item["corrected"] else "") if x)
            self.list.addItem(card_item(title, item["excerpt"], meta, key=item["citation"]))
        self.list.blockSignals(False)
        self.truncated.setVisible(view["truncated"])
        if not self.events:
            self.evidence.clear()
            self.near.clear()
            self.near_title.setVisible(False)
            self._empty_day(view)
            self.timeline_stack.setCurrentIndex(1)
            return
        parts = [f"{len(self.events)} {'event' if len(self.events) == 1 else 'events'}"]
        parts += [f"{timeline.channel_label(k)} {n}" for k, n in sorted(view["channels"].items())]
        parts.append(f"{clock(view['first'])}–{clock(view['last'])} (UTC{view['utc_offset'][:3]}:{view['utc_offset'][3:]})")
        self.summary.setText(" · ".join(parts))
        self.timeline_stack.setCurrentIndex(0)
        pending, self.pending_citation = getattr(self, "pending_citation", None), None
        if not (pending and self.select_citation(pending)):
            self.list.setCurrentRow(0)
        self.w.say(f"{len(self.events)} events on {long_day(self.day)}.")

    def _empty_day(self, view):
        e = self.empty
        for i in reversed(range(e.actions.count())):
            widget = e.actions.itemAt(i).widget()
            if widget:
                widget.deleteLater()
        if not self.has_sources:
            e.title.setText("Nothing recorded yet")
            e.body.setText("Record a meeting or remember selected apps from the Capture menu. "
                           "Everything they save appears here in the order it happened.")
            self._capture_buttons(e)
            return
        channel = self.channel.currentData()
        if channel and view.get("unfiltered_events"):
            e.title.setText("Nothing from that source on this day")
            e.body.setText(f"There is evidence on {long_day(self.day)}, but none from “{self.channel.currentText()}”.")
            e.add(button("Show all sources", "primary", lambda: self.channel.setCurrentIndex(0)))
            return
        e.title.setText(f"No dated evidence for {long_day(self.day)}")
        text = "Nothing was saved with a recorded time on this day."
        if view["undated_sources"]:
            n = view["undated_sources"]
            text += f" {n} source{'s have' if n != 1 else ' has'} no recorded time and can only be found by searching Memory."
        if self.paused:
            text += " Imports are paused, so new evidence is not being saved."
        e.body.setText(text)
        dated = sorted((d for d, n in self.counts.items() if n and d != self.day), reverse=True)
        if dated:
            e.add(button(f"Go to {long_day(dated[0])}", "primary", lambda d=dated[0]: self.show_day(d)))

    def _capture_buttons(self, empty):
        menu = next((a.menu() for a in self.w.menuBar().actions() if a.text() == "Capture"), None)
        if menu is None:
            return
        for action in menu.actions():
            if action.text().startswith("Record a meeting"):
                empty.add(button(action.text(), "primary", action.trigger))

    def _row(self, row):
        self.near.blockSignals(True)
        self.near.clear()
        self.near.blockSignals(False)
        if not 0 <= row < len(self.events):
            self.evidence.clear()
            self.near_title.setVisible(False)
            return
        item = self.events[row]
        self.evidence.open(item["citation"])
        ok, around = self.w.attempt(lambda: timeline.around(self.w.store, item["citation"], 90), quiet=True)
        neighbours = [e for e in around["events"] if not e["current"]] if ok else []
        self.near_title.setVisible(bool(neighbours))
        self.near.setVisible(bool(neighbours))
        self.near.blockSignals(True)
        for e in neighbours:
            self.near.addItem(card_item(f"{offset(e['offset_s'])}  ·  {e['channel_label']}", e["excerpt"],
                                        clock(e["time"]), key=e["citation"]))
        self.near.blockSignals(False)

    def _near_row(self, row):
        if row >= 0:
            self.select_citation(self.near.item(row).data(KEY))

    def select_citation(self, citation):
        for i, item in enumerate(self.events):
            if item["citation"] == citation:
                self.list.setCurrentRow(i)
                self.list.setFocus()
                return True
        self.evidence.open(citation)
        return False

    def reveal(self, citation: str, at_iso: str | None):
        """Show one cited excerpt in its day, as a result of a drilldown elsewhere."""
        self.w.go("timeline")
        if at_iso:
            self.channel.setCurrentIndex(0)
            self.show_day(datetime.fromisoformat(at_iso).astimezone().date().isoformat())
        self.tabs.setCurrentIndex(self.TIMELINE)
        self.pending_citation = citation  # the day loads in the background; select it when it arrives
        return self.select_citation(citation)

    # -- recap

    def load_recap(self):
        day = self.day
        self.w.background("timeline-recap", lambda store, _p: recap.recap(store, day),
                          lambda data: self._show_recap(day, data))

    def _show_recap(self, day, data):
        if day != self.day:
            return
        self.recap_data, self.recap_dirty = data, False
        self.recap_list.blockSignals(True)
        self.recap_list.clear()
        self.recap_rows = []
        for section_ in data["sections"]:
            for item in section_["items"]:
                self.recap_rows.append(item)
                self.recap_list.addItem(card_item(f"{section_['title']}", item["sentence"],
                                                  f"{item['channel_label']} · {clock(item['time'])} · {item['source']}",
                                                  key=item["citation"]))
        self.recap_list.blockSignals(False)
        self.prepare.setEnabled(data["status"] == "ok")
        self.recap_notes.setText("\n".join(data["notes"]))
        self.recap_notes.setVisible(bool(data["notes"]))
        if data["status"] == "ok":
            count = len(self.recap_rows)
            self.recap_summary.setText(f"{count} cited line{'s' if count != 1 else ''} from {data['events']} "
                                       f"excerpts on {long_day(self.day)}. Chosen by wording, not generated.")
            self.recap_stack.setCurrentIndex(0)
            self.recap_list.setCurrentRow(0)
            return
        self.recap_summary.setText("")
        e = self.recap_empty
        e.title.setText("Nothing to recap" if data["status"] == "empty" else "Nothing decided or promised")
        e.body.setText(data["message"])
        self.recap_stack.setCurrentIndex(1)

    def _recap_row(self, row):
        if 0 <= row < len(self.recap_rows):
            self.recap_evidence.open(self.recap_rows[row]["citation"])
        else:
            self.recap_evidence.clear()

    def prepare_followup(self):
        day = self.day
        self.prepare.setEnabled(False)

        def done(run):
            self.prepare.setEnabled(True)
            self.w.refresh()
            self.w.open_run(run["id"])
            self.w.say("Follow-up draft prepared. Read it, then approve the exact version or cancel it.", tone="accent")

        def failed(message):
            self.prepare.setEnabled(True)
            self.w.say(explain(message), tone="danger")

        self.w.run_job("Preparing a follow-up…", lambda store, _p: recap.prepare(store, day), done, failed)

    # -- capture health

    def load_health(self):
        start, end = timeline.day_bounds(self.day)
        self.health_dirty = False
        self.w.run_job("Checking capture health…", lambda store, _p: health.captures(store, start, end),
                       self._health_done, lambda message: self.w.say(explain(message), tone="danger"))

    def _health_done(self, report):
        self.health_records = report["captures"]
        self.health_list.blockSignals(True)
        self.health_list.clear()
        for r in self.health_records:
            label, tone = STATE_TEXT.get(r["state"], (r["state"], "muted"))
            kind = "Meeting" if r["kind"] == "meeting" else "Remembered apps"
            title = f"{clock(r['started']) if r.get('started') else '—'}  ·  {kind}"
            tail = f"{r['observations']} observations" if r["kind"] == "activity" else duration(r.get("duration_s"))
            self.health_list.addItem(card_item(title, r.get("app", ""), f"{label} · {tail}", tone=tone, key=r["id"]))
        self.health_list.blockSignals(False)
        summary = report["summary"]
        if not self.health_records:
            e = self.health_empty
            e.title.setText("No recorded sessions this day")
            e.body.setText("Meetings and remembered apps you start show here, with any gap or warning the recorder noticed. "
                           "Capture only runs when you start it." + (" Imports are paused." if report["imports"] != "on" else ""))
            self.health_summary.setText("")
            self.health_stack.setCurrentIndex(1)
            return
        parts = [f"{summary['total']} session{'s' if summary['total'] != 1 else ''}", f"{summary['ok']} fine"]
        if summary["attention"] or summary["problem"]:
            parts.append(f"{summary['attention'] + summary['problem']} to look at")
        if report["imports"] != "on":
            parts.append("imports paused")
        self.health_summary.setText(" · ".join(parts))
        self.health_stack.setCurrentIndex(0)
        self.health_list.setCurrentRow(0)

    def _health_row(self, row):
        if not 0 <= row < len(self.health_records):
            return
        r = self.health_records[row]
        label, tone = STATE_TEXT.get(r["state"], (r["state"], "muted"))
        self.health_title.setText(r.get("app") or ("Meeting" if r["kind"] == "meeting" else "Remembered apps"))
        while self.health_chips.count():
            item = self.health_chips.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.health_chips.addWidget(chip(label, tone))
        self.health_chips.addStretch(1)
        lines = []
        if r.get("started"):
            lines.append(f"Started {local_stamp(r['started'])}" + (f", ended {local_stamp(r['ended'])}" if r.get("ended") else ""))
        lines.append(f"Length {duration(r.get('duration_s'))}")
        if r["kind"] == "meeting":
            for name, info in r["tracks"].items():
                title = timeline.channel_label(name)
                lines.append(f"{title}: " + ("no audio" if not info["audio_file"] else
                             f"{info['gap_filled_ms'] / 1000:.2f} s filled with silence" if info["gap_filled_ms"] else "continuous"))
            if not r.get("microphone", True):
                lines.append("Your microphone: turned off for this meeting, never opened")
            lines.append(f"Screen text observations: {r['screen_observations']}")
            lines.append("Searchable: " + (", ".join(timeline.channel_label(c) for c in r["indexed"]) or "nothing yet"))
        else:
            lines.append(f"{r['observations']} distinct screen observations saved")
            for q in r["quiet_periods"]:
                lines.append(f"Quiet period {q['from'][11:19]}–{q['to'][11:19]} ({q['seconds']} s)")
            if r["note"]:
                lines.append(r["note"])
        lines += [""] + ([f"• {w}" for w in r["warnings"]] or ["No warnings."])
        self.health_detail.setPlainText("\n".join(lines))
        self.open_folder.setVisible(r["kind"] == "meeting" and r["folder_available"])
        self._folder = r.get("folder")

    def open_recording_folder(self):
        if getattr(self, "_folder", None):
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._folder))
