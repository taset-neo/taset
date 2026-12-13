"""Connections: which agents can use Taset, how to sign in, what they may read and what they did read."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from . import acp



def _ui():
    from . import desktop
    return desktop


class ConnectionsPage(QWidget):
    def __init__(self, window):
        super().__init__()
        d = _ui()
        self.w = window
        self.setObjectName("Page")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(36, 28, 36, 20)
        outer.setSpacing(12)
        outer.addWidget(d.heading("Connections", 1))
        lede = d.text_label(
            "Agents use their own accounts. Taset gives them your shared memory through one audited server, "
            "and every read is logged.", "Lede", 1.02)
        lede.setMaximumWidth(760)
        outer.addWidget(lede)
        body = QWidget()
        self.v = QVBoxLayout(body)
        self.v.setContentsMargins(0, 0, 6, 0)
        self.v.setSpacing(12)

        head = QHBoxLayout()
        head.addWidget(d.section("Agents found on this Mac"), 1)
        head.addWidget(d.button("Look again", "quiet", lambda: self.refresh_agents(force=True),
                                tip="Check this Mac again for installed agents"))
        self.v.addLayout(head)
        self.agents_card = d.card()
        self.agents = QVBoxLayout(self.agents_card)
        self.agents.setContentsMargins(22, 6, 22, 6)
        self.agents.setSpacing(0)
        self.v.addWidget(self.agents_card)
        self.more_toggle = d.button("", "quiet", self._toggle_more)
        self.v.addWidget(self.more_toggle, 0, Qt.AlignmentFlag.AlignLeft)
        self.more_card = d.card()
        self.more = QVBoxLayout(self.more_card)
        self.more.setContentsMargins(22, 6, 22, 6)
        self.more.setSpacing(0)
        self.more_card.setVisible(False)
        self.v.addWidget(self.more_card)

        self.v.addWidget(d.section("Agents in your terminal or editor"))
        term = d.card()
        tv = QVBoxLayout(term)
        tv.setContentsMargins(22, 6, 22, 6)
        row = self.w.controls._row(
            "Claude Code and Codex in a project",
            "Register the memory server for a project folder so the agent can search your shared memory "
            "while it works there, then check that it can reach this workspace.",
            self._buttons([("Set up a project…", "primary", self._inspect)]))
        tv.addWidget(row)
        tv.addWidget(d.divider())
        tv.addWidget(self.w.controls._row(
            "Any terminal prompt",
            "taset brief \"topic\" prints cited context you can pipe into any agent. "
            "taset chat claude \"question\" asks an agent from the terminal with memory attached.",
            d.chip("CLI", "muted")))
        self.v.addWidget(term)

        self.v.addWidget(d.section("What agents may read"))
        share = d.card()
        sv = QVBoxLayout(share)
        sv.setContentsMargins(22, 6, 22, 6)
        self.share_row = self.w.controls._row(
            "Shared sources", " ", self._buttons([("Choose in Sources", None, lambda: self.w.go("sources")),
                                                 ("Privacy report…", "quiet", self.w.controls.open_trust)]))
        sv.addWidget(self.share_row)
        self.v.addWidget(share)

        self.v.addWidget(d.section("Recent agent reads"))
        self.reads_card = d.card()
        self.reads = QVBoxLayout(self.reads_card)
        self.reads.setContentsMargins(22, 12, 22, 12)
        self.reads.setSpacing(6)
        self.v.addWidget(self.reads_card)
        self.v.addStretch(1)
        outer.addWidget(d.scrolled(body), 1)

    def _buttons(self, specs):
        d = _ui()
        holder = QWidget()
        h = QHBoxLayout(holder)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        for text, role, slot in specs:
            h.addWidget(d.button(text, role, slot))
        return holder

    def _inspect(self):
        opener = getattr(self.w, "inspect_connections", None)
        if opener:
            opener()

    def _chat_with(self, agent_id):
        self.w.go("chat")
        self.w.chat.new_chat()
        index = self.w.chat.agent.findData(agent_id)
        if index >= 0:
            self.w.chat.agent.setCurrentIndex(index)
        self.w.chat.input.setFocus()

    def _sign_in(self, entry):
        from .desktop_agents import run_in_terminal
        run_in_terminal(self.w, entry["login"])

    def _toggle_more(self):
        self.more_card.setVisible(not self.more_card.isVisible())
        self._label_more()

    def _label_more(self):
        n = getattr(self, "missing_count", 0)
        self.more_toggle.setVisible(bool(n))
        self.more_toggle.setText(("Hide" if self.more_card.isVisible() else "Show") +
                                 f" {n} more supported agent{'s' if n != 1 else ''} not on this Mac")

    def _changed(self, _agent_id=None):
        self.refresh_agents()
        self.w.chat.refresh_agents()

    def refresh_agents(self, force=False):
        from . import desktop_agent_ui as ui
        d = _ui()
        d.clear_layout(self.agents)
        d.clear_layout(self.more)
        rows = ui.agents(self.w.home, force)
        found = sorted((r for r in rows if r["found"] or r["id"] in {e["id"] for e in acp.CATALOG}),
                       key=lambda r: (not r.get("connected"), not r["ready"], r["name"].casefold()))
        missing = [r for r in rows if r not in found]
        for i, r in enumerate(found):
            if i:
                self.agents.addWidget(d.divider())
            specs = []
            if r.get("connected"):
                specs.append(("Chat", "primary", lambda a=r["id"]: self._chat_with(a)))
                if r.get("login"):
                    specs.append(("Sign in…", None, lambda e=r: self._sign_in(e)))
                specs.append(("Disconnect", "quiet", lambda row=r: ui.disconnect(self.w, row, self._changed)))
            else:
                specs.append(("Connect", "primary", lambda row=r: ui.connect(self.w, row, self._changed)))
            self.agents.addWidget(ui.agent_row(self.w, r, specs))
        if not found:
            self.agents.addWidget(d.text_label(
                "No agents found on this Mac. Install one of the agents below, then choose Look again.",
                "Muted", 0.92))
        for i, r in enumerate(missing):
            if i:
                self.more.addWidget(d.divider())
            specs = [("Website", "quiet", lambda u=r["website"]: self._open(u))] if r.get("website") else []
            self.more.addWidget(ui.agent_row(self.w, r, specs))
        self.missing_count = len(missing)
        self._label_more()
        ui_ids = [r["id"] for r in found]
        from . import agent_catalog
        agent_catalog.mark_asked(self.w.home, ui_ids)

    def on_show(self):
        self.refresh_agents()

    def _open(self, url):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl(url))

    def update_state(self, state):
        d = _ui()
        if not getattr(self, "_agents_loaded", False):
            self.refresh_agents()
            self._agents_loaded = True
        sources = state.get("sources", [])
        shared = sum(1 for s in sources if s.get("agent"))
        self.share_row.body.setText(
            f"{shared} of {len(sources)} sources are shared with agents. New recordings and imports start private."
            if sources else "No sources yet. Recordings and imports start private; share a source in Sources.")
        d.clear_layout(self.reads)
        try:
            from . import audit
            rows = audit.entries(self.w.store, limit=8)
        except Exception:
            rows = []
        for r in rows:
            when = datetime.fromtimestamp(r["at"]).strftime("%d %b %H:%M")
            what = r["request"].get("query") or r["request"].get("queries") or r["request"].get("citation") or ""
            if isinstance(what, list):
                what = " / ".join(map(str, what))
            line = f"{when} · {r['client']} · {r['tool']}" + (f" “{str(what)[:60]}”" if what else "")
            line += f" · {len(r['citations'])} excerpt{'s' if len(r['citations']) != 1 else ''} returned"
            self.reads.addWidget(d.text_label(line, "Body", 0.9, selectable=True))
        if not rows:
            self.reads.addWidget(d.text_label("No agent has read your memory yet.", "Muted", 0.92))
