"""Settings: remember what Claude Code and Codex did. One switch per agent found here, one to share."""

from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QMessageBox, QVBoxLayout, QWidget

from . import agent_traces


def _ui():
    from . import desktop
    return desktop


def ensure_syncer(window):
    """One background reader per window; runs while any agent is turned on."""
    if not any(agent_traces.settings(window.store)["agents"].values()):
        if getattr(window, "trace_syncer", None):
            window.trace_syncer.stop(wait=1)
            window.trace_syncer = None
        return None
    if getattr(window, "trace_syncer", None) is None:
        window.trace_syncer = agent_traces.Syncer(window.home, window.workspace)
        window.trace_syncer.start()
    else:
        window.trace_syncer.nudge()
    return window.trace_syncer


class AgentWorkCard(QWidget):
    def __init__(self, window, row):
        super().__init__()
        d = _ui()
        self.w = window
        card = d.card()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)
        v = QVBoxLayout(card)
        v.setContentsMargins(22, 8, 22, 12)
        v.setSpacing(4)
        self.switches = {}
        cfg = agent_traces.settings(window.store)
        for i, (key, spec) in enumerate(agent_traces.AGENTS.items()):
            if i:
                v.addWidget(d.divider())
            switch = d.Switch(f"Remember what {spec['name']} does")
            switch.clicked.connect(lambda on, k=key: self.toggle(k, on))
            self.switches[key] = switch
            found = cfg["found"][key]
            text = (f"Reads {spec['name']}'s session logs on this Mac: what you asked, the commands it ran, the "
                    "files it changed and how it went, so you and your agents can ask what was done and why. "
                    f"Starts with the last {agent_traces.WINDOW_DAYS} days. Credentials Taset recognizes are removed."
                    if found else f"{spec['name']} has no sessions on this Mac yet.")
            switch.setEnabled(found)
            v.addWidget(row(f"Remember what {spec['name']} does", text, switch))
        v.addWidget(d.divider())
        self.share_switch = d.Switch("Let agents read agent work")
        self.share_switch.clicked.connect(self.toggle_share)
        v.addWidget(row("Let agents read agent work",
                        "Agent work starts private: you and chat inside Taset can ask about it. Turn this on so "
                        "agents connected to this workspace can too. Every read is logged.", self.share_switch))
        foot = QHBoxLayout()
        self.status = d.text_label("", "Meta", 0.88)
        foot.addWidget(self.status, 1)
        self.read_button = d.button("Read now", "quiet", self.read_now)
        foot.addWidget(self.read_button)
        v.addLayout(foot)
        self.refresh()

    def refresh(self):
        cfg = agent_traces.status(self.w.store)
        for key, switch in self.switches.items():
            switch.blockSignals(True)
            switch.setChecked(cfg["agents"][key])
            switch.blockSignals(False)
        self.share_switch.blockSignals(True)
        self.share_switch.setChecked(cfg["share"])
        self.share_switch.setEnabled(any(cfg["agents"].values()))
        self.share_switch.blockSignals(False)
        last = getattr(getattr(self.w, "trace_syncer", None), "last", None) or {}
        n = cfg["sessions"]
        text = f"{n} agent session{'s' if n != 1 else ''} in memory." if n else "Nothing read yet."
        if last.get("error"):
            text += f" Last read failed: {last['error']}"
        self.status.setText(text if any(cfg["agents"].values()) else "Off. Nothing is read.")
        self.read_button.setVisible(any(cfg["agents"].values()))

    def toggle(self, key, on):
        agent_traces.configure(self.w.store, key, on)
        ensure_syncer(self.w)
        self.refresh()
        if on:
            self.w.say(f"Reading {agent_traces.AGENTS[key]['name']} sessions in the background…")

    def toggle_share(self, on):
        store = self.w.store
        if not on:
            agent_traces.share(store, False)
            ensure_syncer(self.w)
            return self.refresh()
        box = QMessageBox(self)
        box.setWindowTitle("Let agents read agent work?")
        box.setText("Share what your coding agents did with connected agents?")
        box.setInformativeText(agent_traces.SHARE_TEXT)
        agree = box.addButton("Agree and share", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is agree:
            agent_traces.share(store, True, consent=agent_traces.SHARE_TEXT)
            ensure_syncer(self.w)
        self.refresh()

    def read_now(self):
        ensure_syncer(self.w)
        self.w.say("Reading agent sessions…")
