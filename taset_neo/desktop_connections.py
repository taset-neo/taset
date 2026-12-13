"""Inspect agent connections without changing them: CLI, registration, live server, sharing."""
from PySide6.QtCore import QSettings, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QInputDialog, QVBoxLayout,
                               QWidget)

# Imported up front: importing the MCP client for the first time inside a Qt worker thread stalls.
import mcp  # noqa: F401
import mcp.client.stdio  # noqa: F401

from . import agentkit, connect as connector
from .desktop import FlowLayout, button, card, chip, heading, scrolled, text_label
from .desktop_capture import Job
from .store import Store

STATE = {"connected": ("Connected", "accent"), "present": ("Registered here", "accent"),
         "different": ("Different settings", "warn"), "missing": ("Not connected", "warn"),
         "cli missing": ("Not installed", "danger"), "unknown": ("Could not tell", "warn")}


def live_check(home, workspace, client, question=None, project=None):
    """Worker-thread task: run the real agent once and check its citations against memory."""
    if question is None:
        return agentkit.demo(home, client)
    store = Store(home, workspace)
    try:
        return agentkit.live_test(store, client, home, workspace, question, project=project)
    finally:
        store.db.close()


def describe(result):
    """Plain-language verdict for a live agent check."""
    title = result["title"]
    if result["ok"]:
        cites = len(result["citations"]["verified"])
        lead = (f"Passed in {result['seconds']:.0f} s. {title} called {', '.join(dict.fromkeys(result['tool_calls']))} "
                f"and cited {cites} excerpt{'s' if cites != 1 else ''} that memory actually returned.")
        if result.get("workspace") == agentkit.DEMO_WORKSPACE:
            lead += " The private demo note stayed hidden."
        return lead + "\n\nAnswer: " + result["answer"]
    return f"Did not pass: {result['problem']}"


def gather(home, workspace, project):
    """Worker-thread task: one live server probe, then each client's read-only status."""
    name, server = connector.server_command(home, workspace)
    live = connector.probe(server)
    store = Store(home, workspace)
    try:
        return [connector.inspect(c, home, workspace, cwd=project if c == "claude" else None,
                                  store=store, check_server=lambda _s: live) for c in ("claude", "codex")]
    finally:
        store.db.close()


class ConnectionsDialog(QDialog):
    def __init__(self, window, connect, terminal):
        super().__init__(window)
        self.w, self.connect, self.terminal = window, connect, terminal
        self.settings = QSettings("Taset", "Taset Neo")
        self.project = self.settings.value("claude_project", "") or None
        self.job = None
        self.tests, self.test_labels = {}, {}
        self.setWindowTitle("Agent connections")
        self.setMinimumSize(700, 600)
        layout = QVBoxLayout(self)
        layout.addWidget(heading("Agent connections", 1))
        layout.addWidget(text_label("This checks what Claude Code and Codex would find right now. It starts the memory "
                                    "server the way an agent does, and changes nothing."))
        self.status = text_label("Checking…", "Meta", 0.92)
        layout.addWidget(self.status)
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 6, 0)
        self.body_layout.setSpacing(12)
        layout.addWidget(scrolled(self.body), 1)
        buttons = QDialogButtonBox()
        self.again = buttons.addButton("Check again", QDialogButtonBox.ButtonRole.ActionRole)
        self.again.clicked.connect(self.run)
        buttons.addButton(QDialogButtonBox.StandardButton.Close).clicked.connect(self.reject)
        layout.addWidget(buttons)
        self.run()

    def run(self):
        if self.job and self.job.isRunning():
            return
        self.again.setEnabled(False)
        self.status.setText("Checking…")
        home, workspace, project = self.w.home, self.w.workspace, self.project
        self.job = Job(lambda: gather(home, workspace, project), self)
        self.job.result.connect(self.show_results)
        self.job.failed.connect(self.failed)
        self.job.start()

    def failed(self, message):
        self.again.setEnabled(True)
        self.status.setText("The check could not run: " + message)

    def clear(self):
        while self.body_layout.count():
            item = self.body_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def show_results(self, results):
        self.again.setEnabled(True)
        self.results = results
        self.clear()
        first = results[0]
        server = first["server"]
        panel = card()
        pv = QVBoxLayout(panel)
        pv.setContentsMargins(20, 14, 20, 14)
        row = QHBoxLayout()
        row.addWidget(heading("Taset memory server", 3), 1)
        self.server_chip = chip(f"Starts · {len(server['tools'])} tools · {server['ms']} ms" if server.get("ok")
                                else "Did not start", "accent" if server.get("ok") else "danger")
        row.addWidget(self.server_chip)
        pv.addLayout(row)
        pv.addWidget(text_label(
            ("Tools offered to agents: " + ", ".join(server["tools"]) + "." if server.get("ok")
             else "Error: " + server.get("error", "unknown")), "Meta", 0.9))
        shared, total = first.get("shared_sources", 0), first.get("total_sources", 0)
        self.sharing = text_label(f"{shared} of {total} source{'s' if total != 1 else ''} shared with agents. "
                                  "Agents can read only shared sources.", "Body", 0.94)
        pv.addWidget(self.sharing)
        pv.addWidget(button("Open Sources to change sharing", "quiet", self._open_sources))
        self.body_layout.addWidget(panel)
        for r in results:
            self.body_layout.addWidget(self._client_card(r))
        self.body_layout.addStretch(1)
        ready = [r["title"] for r in results if r["registration"]["state"] in ("connected", "present")
                 and r["server"].get("ok")]
        self.status.setText(("Ready for " + " and ".join(ready) + ".") if ready else "No agent is connected yet.")

    def _client_card(self, r):
        client = r["client"]
        panel = card()
        panel.setProperty("client", client)
        v = QVBoxLayout(panel)
        v.setContentsMargins(20, 14, 20, 14)
        v.setSpacing(6)
        top = QHBoxLayout()
        top.addWidget(heading(r["title"], 3), 1)
        label, tone = STATE[r["registration"]["state"]]
        reg = chip(label, tone)
        reg.setObjectName("Chip")
        top.addWidget(reg)
        v.addLayout(top)
        cli = r["cli"]
        v.addWidget(text_label(f"Command line: {cli['path']} · {cli['version'] or 'version unknown'}" if cli["found"]
                               else "Command line: not found for this account.", "Meta", 0.9, selectable=True))
        v.addWidget(text_label(r["registration"]["detail"], "Body", 0.94))
        step = text_label("Next: " + r["next_step"], "Body", 0.94, selectable=True)
        step.setAccessibleName(f"{r['title']} next step")
        v.addWidget(step)
        if client == "claude":
            v.addWidget(text_label("Claude Code registers per project folder. Choose the folder you work in to check it: "
                                   + (self.project or "none chosen") + ".", "Meta", 0.9))
        actions = FlowLayout(spacing=8)
        if client == "claude":
            actions.addWidget(button("Choose project folder…", None, self.choose_project))
        if not cli["found"]:
            actions.addWidget(button(f"Get {r['title']}…", None, lambda c=client: QDesktopServices.openUrl(
                QUrl(connector.DOCS[c]))))
        else:
            actions.addWidget(button("Sign in with my account…", None, lambda c=client: self.terminal(c, True)))
            actions.addWidget(button("Connect this workspace…", "primary" if r["registration"]["state"] == "missing" else None,
                                     lambda c=client: self._connect(c)))
        actions.addWidget(button("Copy manual command", "quiet", lambda r=r: self.copy_command(r)))
        v.addLayout(actions)
        if cli["found"]:
            tests = FlowLayout(spacing=8)
            demo = button("Try the demo", None, lambda c=client: self.live(c),
                          tip="Runs the agent once on a separate synthetic workspace. Your sources are not used.")
            demo.setAccessibleName(f"Try the {r['title']} demo")
            tests.addWidget(demo)
            tests.addWidget(button("Ask my own question…", "quiet", lambda c=client: self.ask(c),
                                   tip="Runs the agent once on this workspace's shared sources."))
            v.addLayout(tests)
            label = text_label("Live check: runs the agent once and confirms every citation it gives came from "
                               "Taset memory.", "Meta", 0.9, selectable=True)
            label.setAccessibleName(f"{r['title']} live check result")
            self.test_labels[client] = label
            v.addWidget(label)
        return panel

    def ask(self, client):
        question, ok = QInputDialog.getText(self, "Ask with your shared sources",
                                            "A question your shared sources can answer:")
        if ok and question.strip():
            self.live(client, question.strip())

    def live(self, client, question=None):
        running = self.tests.get(client)
        if running and running.isRunning():
            return
        label = self.test_labels[client]
        label.setText(f"Running {connector.TITLES[client]}… this usually takes 15–40 seconds.")
        home, workspace = self.w.home, self.w.workspace
        project = self.project if client == "claude" else None
        job = Job(lambda: live_check(home, workspace, client, question, project), self)
        job.result.connect(lambda result, c=client: self.test_labels[c].setText(describe(result)))
        job.failed.connect(lambda message, c=client: self.test_labels[c].setText("The check could not run: " + message))
        self.tests[client] = job
        job.start()

    def choose_project(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose the Claude Code project")
        if folder:
            self.project = folder
            self.settings.setValue("claude_project", folder)
            self.run()

    def _connect(self, client):
        self.connect(client)

    def copy_command(self, r):
        shown = connector.register(r["client"], self.w.home, self.w.workspace, show=True)["command"]
        QGuiApplication.clipboard().setText(shown)
        self.w.say("Registration command copied. Nothing was run.")

    def _open_sources(self):
        self.accept()
        self.w.go("sources")
