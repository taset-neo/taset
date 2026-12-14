"""Today: the home page. One day at a glance, with a way into chat, the timeline and approvals."""

from __future__ import annotations

from datetime import date, datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout, QWidget

from . import today


def _ui():
    from . import desktop
    return desktop


class Bar(QWidget):
    """A thin horizontal bar for a share of the day."""

    def __init__(self, share):
        super().__init__()
        self.share = max(0.0, min(1.0, share))
        self.setFixedHeight(8)
        self.setMinimumWidth(80)

    def paintEvent(self, _):
        d = _ui()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(d.THEME["chip"]))
        p.drawRoundedRect(self.rect(), 4, 4)
        if self.share:
            r = self.rect()
            r.setWidth(max(6, int(r.width() * self.share)))
            p.setBrush(QColor(d.THEME["accent"]))
            p.drawRoundedRect(r, 4, 4)


def _rule():
    """A vertical hairline between stats."""
    line = QFrame()
    line.setObjectName("Divider")
    line.setFixedWidth(1)
    line.setStyleSheet("min-height: 0; max-height: 9999px;")
    return line


class Tile(QWidget):
    """One number in the stats strip: a small label, the value, a note."""

    def __init__(self, label, value="", note=""):
        super().__init__()
        d = _ui()
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 10, 16, 10)
        v.setSpacing(2)
        v.addWidget(d.text_label(label, "Meta", 0.85))
        self.value = d.heading(value, 2)
        v.addWidget(self.value)
        self.note = d.text_label(note, "Meta", 0.82)
        v.addWidget(self.note)

    def set(self, value, note=""):
        self.value.setText(value)
        self.note.setText(note)


class TodayPage(QWidget):
    def __init__(self, window):
        super().__init__()
        d = _ui()
        self.w = window
        self.setObjectName("Page")
        self.day = date.today().isoformat()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(36, 26, 36, 18)
        outer.setSpacing(12)
        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(4)
        self.title = d.heading("Today", 1)
        titles.addWidget(self.title)
        self.lede = d.text_label("", "Lede", 1.0)
        self.lede.setToolTip("Only you see this page. Nothing here is sent anywhere.")
        titles.addWidget(self.lede)
        head.addLayout(titles, 1)
        head.addWidget(d.button("Open timeline", "quiet", self._timeline), 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(head)

        self.alert = d.card()
        av = QHBoxLayout(self.alert)
        av.setContentsMargins(18, 12, 18, 12)
        self.alert_text = d.text_label("", "Body", 0.95)
        av.addWidget(self.alert_text, 1)
        av.addWidget(d.button("Fix it…", "primary", lambda: self.w.recording_card.permissions()), 0,
                     Qt.AlignmentFlag.AlignVCenter)
        self.alert.setVisible(False)
        outer.addWidget(self.alert)

        body = QWidget()
        self.body = QVBoxLayout(body)
        self.body.setContentsMargins(0, 0, 6, 0)
        self.body.setSpacing(14)
        self.body.addWidget(self._ask_box())
        strip = d.card()
        tiles = QHBoxLayout(strip)
        tiles.setContentsMargins(6, 4, 6, 4)
        tiles.setSpacing(0)
        self.t_time = Tile("On screen", note="estimated from readings")
        self.t_recorded = Tile("Recorded")
        self.t_meetings = Tile("Meetings")
        self.t_waiting = Tile("Waiting for you")
        self.t_waiting.setCursor(Qt.CursorShape.PointingHandCursor)
        self.t_waiting.setToolTip("Open Automations")
        self.t_waiting.mousePressEvent = lambda _e: self.w.go("review")
        for i, t in enumerate((self.t_time, self.t_recorded, self.t_meetings, self.t_waiting)):
            if i:
                tiles.addWidget(_rule())
            tiles.addWidget(t, 1)
        self.body.addWidget(strip)

        self.empty = d.card()
        ev = QVBoxLayout(self.empty)
        ev.setContentsMargins(22, 18, 22, 18)
        ev.setSpacing(8)
        ev.addWidget(d.heading("Nothing recorded yet today", 3))
        ev.addWidget(d.text_label(
            "Work as usual with recording on. This page fills itself: where your time went, what you decided and "
            "promised, each with the moment it came from. Then ask about any of it above.", "Body"))
        er = QHBoxLayout()
        self.turn_on = d.button("Turn on recording…", "primary", lambda: self.w.go("controls"))
        er.addWidget(self.turn_on)
        er.addWidget(d.button("Import a file…", None, lambda: self.w.sources.choose_files()))
        er.addWidget(d.button("Ask an agent", "quiet", lambda: self.w.go("chat")))
        er.addStretch(1)
        ev.addLayout(er)
        self.body.addWidget(self.empty)

        columns = QHBoxLayout()
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(14)
        self.apps_card, self.apps = self._panel("Where your time went")
        left.addWidget(self.apps_card)
        self.sites_card, self.sites = self._panel("Sites")
        left.addWidget(self.sites_card)
        left.addStretch(1)
        right = QVBoxLayout()
        right.setSpacing(14)
        self.recap_card, self.recap = self._panel("Decisions, commitments and questions")
        right.addWidget(self.recap_card)
        self.meet_card, self.meet = self._panel("Meetings")
        right.addWidget(self.meet_card)
        right.addStretch(1)
        columns.addLayout(left, 1)
        columns.addLayout(right, 1)
        self.columns = QWidget()
        self.columns.setLayout(columns)
        self.body.addWidget(self.columns)
        self.body.addStretch(1)
        outer.addWidget(d.scrolled(body), 1)

    def _panel(self, title):
        d = _ui()
        card = d.card()
        v = QVBoxLayout(card)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(8)
        v.addWidget(d.section(title))
        inner = QVBoxLayout()
        inner.setSpacing(6)
        v.addLayout(inner)
        return card, inner

    def _ask_box(self):
        """The first thing on Today: ask about your day, or pick a suggestion."""
        d = _ui()
        from . import acp
        box = d.card()
        v = QVBoxLayout(box)
        v.setContentsMargins(16, 14, 16, 12)
        v.setSpacing(10)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.question = QLineEdit()
        self.question.setObjectName("Ask")
        self.question.setFont(d.font(1.08))
        self.question.setPlaceholderText("Ask anything about your work… “What did I promise Priya?”")
        self.question.setAccessibleName("Ask about your day")
        self.question.returnPressed.connect(self._ask)
        row.addWidget(self.question, 1)
        self.ask = d.button("Ask", "primary", self._ask)
        row.addWidget(self.ask)
        v.addLayout(row)
        chips = QHBoxLayout()
        chips.setSpacing(6)
        for i, (name, _) in enumerate(acp.STARTERS):
            chips.addWidget(d.button(name, "chip", lambda i=i: self._chat(i)))
        chips.addStretch(1)
        v.addLayout(chips)
        return box

    def _ask(self):
        text = self.question.text().strip()
        if not text:
            self.question.setFocus()
            return
        self.question.clear()
        self.w.go("chat")
        self.w.chat.new_chat()
        self.w.chat.send(text)

    def _chat(self, index):
        from . import acp
        self.w.go("chat")
        self.w.chat.new_chat()
        self.w.chat.send(acp.STARTERS[index][1])

    def _timeline(self):
        self.w.show_today()

    def _open(self, citation):
        from .desktop import EvidenceDialog
        EvidenceDialog(self.w, [citation], "Evidence").exec()

    def show_recording(self, status):
        """A banner when recording is on but saving nothing (no permission, or an error)."""
        from .desktop_recording import problem
        message = problem(status or {})
        self.alert_text.setText(message or "")
        self.alert.setVisible(bool(message))

    def update_state(self, state):
        card = getattr(self.w, "recording_card", None)
        self.show_recording(getattr(card, "status_now", None))
        day = date.today().isoformat()
        runs = sum(1 for r in state.get("runs", []) if r["state"] == "ready")
        suggestions = len(state.get("suggestions", []))
        # Seconds on a large memory: summarized on a worker so the window never freezes.
        self.w.background("today", lambda store, _p: today.summary(store, day, runs=runs, suggestions=suggestions),
                          lambda data: self._show(day, data),
                          lambda message: self.lede.setText(f"Today could not be summarized: {message}"))

    def _show(self, day, data):
        d = _ui()
        self.day = day
        self.data = data
        now = datetime.now()
        self.title.setText(f"{now:%A}, {now.day} {now:%B}")
        self.lede.setText(story(data))
        from . import recorder
        self.lede.setToolTip("Only you see this page. " + (
            "Agents can read your recordings." if recorder.settings(self.w.store)["share"]
            else "Your recordings are private to you."))
        meetings = data["meetings"]
        names = {"screen": ("screen reading", "screen readings"), "microphone": ("line you said", "lines you said"),
                 "system": ("line you heard", "lines you heard")}
        self.t_recorded.set(str(data["readings"]), ", ".join(
            f"{n} {names.get(k, (k, k))[n != 1]}" for k, n in sorted(data["channels"].items(), key=lambda x: -x[1])[:3])
            or "nothing yet")
        self.t_time.set(today.duration(data["tracked_seconds"]) if data["tracked_seconds"] else "—",
                        "estimated from screen readings")
        self.t_meetings.set(str(len(meetings)), f"{sum(m['minutes'] for m in meetings)} min" if meetings else "none")
        self.t_waiting.set(str(data["waiting"]), "in Automations" if data["waiting"] else "all clear")
        has = bool(data["readings"])
        self.empty.setVisible(not has)
        self.turn_on.setVisible(not recorder.settings(self.w.store)["on"])  # already on: don't offer it again
        self.columns.setVisible(True)
        for layout in (self.apps, self.sites, self.meet, self.recap):
            d.clear_layout(layout)
        total = max(1, data["tracked_seconds"])
        for a in data["apps"]:
            row = QHBoxLayout()
            name = d.text_label(a["app"], "Body", 0.95)
            name.setFixedWidth(150)
            row.addWidget(name)
            row.addWidget(Bar(a["seconds"] / total), 1)
            row.addWidget(d.text_label(today.duration(a["seconds"]), "Meta", 0.88))
            holder = QWidget()
            holder.setLayout(row)
            self.apps.addWidget(holder)
        if not data["apps"]:
            self.apps.addWidget(d.text_label("Appears once screen recording has run today.", "Muted", 0.92))
        for s in data["sites"]:
            self.sites.addWidget(d.text_label(f"{s['site']} · {s['readings']} reading{'s' if s['readings'] != 1 else ''}", "Body", 0.92))
        self.sites_card.setVisible(bool(data["sites"]))
        for m in meetings:
            self.meet.addWidget(d.text_label(
                f"{datetime.fromtimestamp(m['first']).strftime('%H:%M')} · {m['app']} · {m['minutes']} min", "Body", 0.92))
        if not meetings:
            self.meet.addWidget(d.text_label("No meetings recorded today.", "Muted", 0.92))
        for section in data["recap"]:
            self.recap.addWidget(d.text_label(section["title"], "H3"))
            for item in section["items"]:
                lab = QLabel(f'<a href="{item["citation"]}" style="text-decoration:none">{item["time"][11:16]}</a>'
                             f' &nbsp;{_escape(item["sentence"])}')
                lab.setWordWrap(True)
                lab.setTextFormat(Qt.TextFormat.RichText)
                lab.setObjectName("Body")
                lab.setFont(d.font(0.94))
                lab.linkActivated.connect(self._open)
                lab.setToolTip("Open the evidence")
                self.recap.addWidget(lab)
            if section["more"]:
                self.recap.addWidget(d.text_label(f"and {section['more']} more in the Recap tab", "Meta", 0.85))
        if not data["recap"]:
            screen_only = has and data["screen_readings"] == data["readings"]
            self.recap.addWidget(d.text_label(
                "These come from meetings and notes, not screen text (it may be someone else's words). "
                "Ask about what you saw above." if screen_only
                else "Nothing recorded today states a decision, commitment or open question yet." if has
                else "Decisions and commitments from your meetings and notes appear here, each with its evidence.",
                "Muted", 0.92))


def story(data):
    """Today's header line: when you worked and where, in one sentence."""
    if not data.get("readings"):
        return "Your day, told from what Taset recorded. Every line opens its evidence."
    apps = [a["app"] for a in data.get("apps", [])[:3]]
    where = (apps[0] if len(apps) == 1 else ", ".join(apps[:-1]) + " and " + apps[-1]) if apps else ""
    when = f"From {data['first'][11:16]} to {data['last'][11:16]}" if data.get("first") else "Today"
    return f"{when}, mostly in {where}." if where else f"{when}: {data['readings']} things recorded."


def _escape(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
