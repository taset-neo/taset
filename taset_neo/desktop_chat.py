"""Chat: run Claude Code, Codex, Gemini, Hermes or any ACP agent inside Taset, with memory attached.

The page mirrors what the agent itself does (messages, thinking, plans, tool calls and
permission requests) instead of being its own harness. The agent signs in with its own
account. Taset memory reaches it only through the audited memory server.
"""

from __future__ import annotations

import re
import threading
import uuid

from PySide6.QtCore import QObject, QSettings, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import acp

APPROVAL = [("ask", "Ask before tools"), ("memory-only", "Memory only")]
SCOPE = [("all", "All my memory"), ("shared", "Shared memory only")]
# Said wherever a chat is allowed to read private memory. Only Claude Code can be started without the
# person's own tools; other agents load whatever their own settings list.
OTHER_TOOLS = ("Claude Code runs here with Taset's memory tools only. Other agents (Codex, Gemini and others) also "
               "load the tools and connectors from your own settings for that agent, so what they read could be "
               "passed to those. Taset asks you before any tool that is not its own memory runs, or declines it "
               "when you choose “Memory only”.")
CONNECT = "__connect__"
STATUS_TONE = {"completed": "accent", "failed": "danger", "in_progress": "warn", "pending": "muted"}
STATUS_TEXT = {"completed": "Done", "failed": "Failed", "in_progress": "Running", "pending": "Starting…"}


def _ui():
    from . import desktop
    return desktop


class Bridge(QObject):
    event = Signal(dict)
    permission = Signal(dict, list, object)
    finished = Signal(str, object)


def linkify(text):
    """Number citations and turn them into links the page can open as evidence."""
    order = []

    def number(match):
        ref = match.group(1)
        if ref not in order:
            order.append(ref)
        return f"[[{order.index(ref) + 1}]](cite:{ref})"

    return re.sub(r"\[(" + acp.CITATION.pattern + r")\]", number, text), order


class Composer(QPlainTextEdit):
    submit = Signal()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (
                event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.submit.emit()
            return
        super().keyPressEvent(event)


class ToolRow(QFrame):
    def __init__(self, event):
        super().__init__()
        d = _ui()
        self.setObjectName("ToolRow")
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 8, 12, 8)
        v.setSpacing(4)
        top = QHBoxLayout()
        self.toggle = QPushButton("›")
        self.toggle.setObjectName("Disclosure")
        self.toggle.setFixedWidth(22)
        self.toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle.setAccessibleName("Show details")
        self.toggle.clicked.connect(self.flip)
        top.addWidget(self.toggle)
        self.title = d.text_label("", "Body", 0.92)
        top.addWidget(self.title, 1)
        self.state = d.chip()
        top.addWidget(self.state)
        v.addLayout(top)
        self.detail = d.text_label("", "Meta", 0.85, selectable=True)
        self.detail.setVisible(False)
        v.addWidget(self.detail)
        self.update_from(event)

    def update_from(self, event):
        d = _ui()
        if event.get("title"):
            title = event["title"]
            memory = acp.is_memory_tool({"title": title})
            friendly = {"context_packet": "Searched your memory", "context_search": "Searched your memory",
                        "evidence_read": "Read an excerpt", "evidence_around": "Read nearby evidence",
                        "timeline_day": "Read a day's timeline", "recap_day": "Read a day's recap",
                        "memory_status": "Checked what is shared", "workflow_preview": "Prepared a draft for your approval"}
            name = next((k for k in friendly if k in title), None)
            self.title.setText(("Memory · " + friendly.get(name, "Read your memory")) if memory else title)
        status = event.get("status")
        if status:
            self.status = status
            d.set_chip(self.state, STATUS_TEXT.get(status, status), STATUS_TONE.get(status, "muted"))
            self.state.setVisible(status == "failed")  # a step that worked needs no badge
        extra = event.get("detail") or ""
        if event.get("locations"):
            extra = "\n".join(event["locations"]) + ("\n" + extra if extra else "")
        if extra:
            self.detail.setText(extra[:3000])

    def flip(self):
        show = not self.detail.isVisible()
        self.detail.setVisible(show and bool(self.detail.text()))
        self.toggle.setText("⌄" if show else "›")


INTERNAL_TOOLS = ("ToolSearch",)  # the agent finding its own tools: plumbing, never shown


class Steps(QFrame):
    """What the agent did for one answer, folded into one quiet line (open it to see each step)."""

    def __init__(self):
        super().__init__()
        d = _ui()
        self.setObjectName("Steps")
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 2, 0, 2)
        v.setSpacing(4)
        self.head = QPushButton("")
        self.head.setObjectName("StepsHead")
        self.head.setFlat(True)
        self.head.setCursor(Qt.CursorShape.PointingHandCursor)
        self.head.setStyleSheet(f"text-align: left; border: none; padding: 2px 0; background: transparent; "
                                f"color: {d.THEME['muted']};")
        self.head.setFont(d.font(0.9))
        self.head.clicked.connect(self.flip)
        v.addWidget(self.head)
        self.body = QWidget()
        self.rows = QVBoxLayout(self.body)
        self.rows.setContentsMargins(14, 0, 0, 0)
        self.rows.setSpacing(4)
        self.body.setVisible(False)
        v.addWidget(self.body)
        self.items, self.working, self.now = [], True, "Working…"
        self.refresh()

    def add(self, widget):
        self.rows.addWidget(widget)
        self.items.append(widget)
        self.refresh()
        return widget

    def doing(self, text):
        self.now = text
        self.refresh()

    def finish(self):
        self.working = False
        self.refresh()

    def summary(self):
        tools = [w for w in self.items if isinstance(w, ToolRow)]
        failed = sum(1 for w in tools if getattr(w, "status", "") == "failed")
        memory = all(w.title.text().startswith("Memory") for w in tools) if tools else False
        what = "Used your memory" if memory else "Worked"
        text = f"{what} · {len(tools)} step{'s' if len(tools) != 1 else ''}" if tools else "Thought it through"
        return text + (f" · {failed} didn't work" if failed else "")

    def refresh(self):
        arrow = "⌄" if self.body.isVisible() else "›"
        self.head.setText(f"{self.now}" if self.working else f"{self.summary()}  {arrow}")
        self.head.setAccessibleName(self.head.text() + (". Press to show the steps" if not self.working else ""))

    def flip(self):
        self.body.setVisible(not self.body.isVisible())
        self.refresh()


class PermissionCard(QFrame):
    def __init__(self, tool_call, options, holder, policy_note=""):
        super().__init__()
        d = _ui()
        self.setObjectName("Approval")
        self.holder = holder
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(8)
        v.addWidget(d.text_label("The agent asks before it continues", "Section"))
        v.addWidget(d.text_label(tool_call.get("title") or "An action", "Body", 1.0, selectable=True))
        raw = tool_call.get("rawInput")
        if isinstance(raw, dict) and raw:
            shown = "\n".join(f"{k}: {str(val)[:300]}" for k, val in list(raw.items())[:6])
            v.addWidget(d.text_label(shown, "Path", 0.85, selectable=True))
        row = QHBoxLayout()
        self.buttons = []
        for option in options:
            kind = option.get("kind", "")
            role = "primary" if kind == "allow_once" else ("quiet" if kind.startswith("reject") else None)
            b = d.button(option.get("name") or kind, role)
            b.clicked.connect(lambda _=False, o=option: self.choose(o.get("optionId"), o.get("name")))
            row.addWidget(b)
            self.buttons.append(b)
        row.addStretch(1)
        v.addLayout(row)
        self.result = d.text_label("", "Meta", 0.85)
        self.result.setVisible(False)
        v.addWidget(self.result)

    def choose(self, option_id, name="Cancelled"):
        if self.holder["event"].is_set():
            return
        self.holder["choice"] = option_id
        self.holder["event"].set()
        for b in self.buttons:
            b.setEnabled(False)
        self.result.setText(f"You chose: {name}")
        self.result.setVisible(True)


class ChatPage(QWidget):
    recents_changed = Signal()

    def __init__(self, window):
        super().__init__()
        d = _ui()
        self.w = window
        self.setObjectName("Page")
        self.bridge = Bridge(self)
        self.bridge.event.connect(self._event)
        self.bridge.permission.connect(self._permission)
        self.bridge.finished.connect(self._finished)
        self.chat: acp.Chat | None = None
        self.chat_id = None
        self.events: list = []
        self.busy = False
        self.waiting: list = []
        self.current_text = None
        self.current_raw = ""
        self.tools: dict[str, ToolRow] = {}
        self.steps = None
        self.settings = QSettings("Taset", "Taset Neo")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 18, 28, 16)
        outer.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.agent = QComboBox()
        self.agent.setAccessibleName("Agent")
        self.agent.setMinimumWidth(190)
        bar.addWidget(self.agent)
        self.approval = QComboBox()
        self.approval.setAccessibleName("Approval")
        for key, label in APPROVAL:
            self.approval.addItem(label, key)
        self.approval.setToolTip("Ask before tools: you approve each action the agent wants to take.\n"
                                 "Memory only: the agent can read shared memory and answer, nothing else.")
        saved = self.settings.value("chat/approval", "ask")
        self.approval.setCurrentIndex(max(0, [k for k, _ in APPROVAL].index(saved) if saved in dict(APPROVAL) else 0))
        self.approval.currentIndexChanged.connect(
            lambda _: self.settings.setValue("chat/approval", self.approval.currentData()))
        bar.addWidget(self.approval)
        self.scope = QComboBox()
        self.scope.setAccessibleName("Memory this chat may read")
        for key, label in SCOPE:
            self.scope.addItem(label, key)
        self.scope.setToolTip("All my memory: this chat may read everything Taset recorded, private sources "
                              "included. Excerpts it reads go to the agent's provider.\n"
                              "Shared memory only: just the sources you shared with agents.")
        self.scope.setCurrentIndex(1)
        if self.settings.value("chat/scope", "") == "all":
            self.scope.setCurrentIndex(0)
        self.scope.activated.connect(self._scope_chosen)
        bar.addWidget(self.scope)
        self.state_chip = d.chip("")
        self.state_chip.setVisible(False)
        bar.addWidget(self.state_chip)
        bar.addStretch(1)
        self.new_button = d.button("New chat", "quiet", self.new_chat, tip="Start a new conversation (⌘N)")
        bar.addWidget(self.new_button)
        outer.addLayout(bar)

        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)
        self.stack.addWidget(self._welcome())
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        body.setObjectName("ScrollBody")
        self.thread = QVBoxLayout(body)
        self.thread.setContentsMargins(4, 4, 4, 4)
        self.thread.setSpacing(10)
        self.thread.addStretch(1)
        self.scroll.setWidget(body)
        self.stack.addWidget(self.scroll)

        composer = d.card("Composer")
        cv = QVBoxLayout(composer)
        cv.setContentsMargins(14, 10, 10, 10)
        cv.setSpacing(6)
        self.input = Composer()
        self.input.setObjectName("ComposerInput")
        self.input.setPlaceholderText("Ask about anything you've seen, said or heard, or describe a task")
        self.input.setFixedHeight(64)
        self.input.setAccessibleName("Message")
        self.input.submit.connect(self.send)
        self.input.textChanged.connect(self._warm)
        cv.addWidget(self.input)
        row = QHBoxLayout()
        self.hint = d.text_label("Enter to send · Shift+Enter for a new line", "Meta", 0.82)
        row.addWidget(self.hint, 1)
        self.send_button = d.button("Send", "primary", lambda: self.stop() if self.busy else self.send())
        row.addWidget(self.send_button)
        cv.addLayout(row)
        outer.addWidget(composer)

        self.render_timer = QTimer(self)
        self.render_timer.setSingleShot(True)
        self.render_timer.setInterval(60)
        self.render_timer.timeout.connect(self._render_text)
        self.refresh_agents()
        from . import governance
        if not governance.chat_tools_allowed():
            self.approval.setCurrentIndex(1)
            self.approval.setEnabled(False)
            self.approval.setToolTip("Your organization allows agents here to read memory and answer only.")

    # -- building blocks

    def _welcome(self):
        d = _ui()
        page = QWidget()
        v = QVBoxLayout(page)
        v.addStretch(2)
        mira = d.MiraView(64)
        v.addWidget(mira, 0, Qt.AlignmentFlag.AlignHCenter)
        title = d.heading("How can I help today?", 2)
        title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        v.addWidget(title)
        sub = d.text_label("From everything you've seen, said or heard, with a citation for each fact.", "Lede")
        sub.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        v.addWidget(sub)
        v.addSpacing(10)
        grid = QGridLayout()
        grid.setSpacing(10)
        self.starters = []
        big = acp.STARTERS[:2]
        descriptions = ["Today's work, key moments, decisions and loose ends",
                        "Commitments from the last few days you may have missed"]
        for i, ((name, prompt), desc) in enumerate(zip(big, descriptions)):
            b = QPushButton(f"{name}\n{desc}")
            b.setObjectName("StarterBig")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setAccessibleName(name)
            b.clicked.connect(lambda _=False, p=prompt: self.send(p))
            grid.addWidget(b, i, 0, 1, 4)
            self.starters.append(b)
        for i, (name, prompt) in enumerate(acp.STARTERS[2:]):
            b = QPushButton(name)
            b.setObjectName("Starter")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, p=prompt: self.send(p))
            grid.addWidget(b, 2, i)
            self.starters.append(b)
        holder = QWidget()
        holder.setMaximumWidth(760)
        holder.setLayout(grid)
        v.addWidget(holder, 0, Qt.AlignmentFlag.AlignHCenter)
        self.welcome_note = d.text_label("", "Meta", 0.86)
        self.welcome_note.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        v.addWidget(self.welcome_note)
        self.found_box = QWidget()
        self.found = QHBoxLayout(self.found_box)
        self.found.setContentsMargins(0, 4, 0, 0)
        self.found.setSpacing(8)
        v.addWidget(self.found_box, 0, Qt.AlignmentFlag.AlignHCenter)
        v.addStretch(3)
        return page

    def refresh_agents(self, force=False):
        """The agent menu lists connected agents only; agents found but not connected are offered."""
        from . import desktop_agent_ui as ui
        d = _ui()
        current = self.agent.currentData() or self.settings.value("chat/agent", "claude")
        self.agent.blockSignals(True)
        self.agent.clear()
        rows = ui.agents(self.w.home, force)
        self.available = {a["id"]: a for a in rows}
        connected = [a for a in rows if a.get("connected")]
        for a in connected:
            label = a["name"] if a["ready"] else f"{a['name']} (needs {', '.join(a['missing'])})"
            self.agent.addItem(ui.icon(a["id"], 18), label, a["id"])
            self.agent.setItemData(self.agent.count() - 1, a["about"], Qt.ItemDataRole.ToolTipRole)
        self.agent.addItem("Connect an agent…", CONNECT)
        index = self.agent.findData(current)
        if index < 0 or current == CONNECT:
            index = 0
        self.agent.setCurrentIndex(index)
        self.agent.blockSignals(False)
        if not getattr(self, "_agent_wired", False):
            self.agent.currentIndexChanged.connect(self._agent_changed)
            self._agent_wired = True
        d.clear_layout(self.found)
        offer = [a for a in rows if a["found"] and not a.get("connected")]
        for a in offer[:5]:
            b = QPushButton(ui.icon(a["id"], 18), f"Connect {a['name']}")
            b.setObjectName("Starter")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(ui.describe(a))
            b.clicked.connect(lambda _=False, row=a: ui.connect(self.w, row, self._connected))
            self.found.addWidget(b)
        self.found_box.setVisible(bool(offer))
        if connected:
            names = ", ".join(a["name"] for a in connected[:3]) + ("…" if len(connected) > 3 else "")
            self.welcome_note.setText(f"Connected: {names}." + (
                " Also found on this Mac:" if offer else ""))
        elif offer:
            self.welcome_note.setText("Found on this Mac. Connect an agent to chat with it here; "
                                      "it signs in with its own account.")
        else:
            self.welcome_note.setText("No agent found on this Mac yet. Connections lists the agents Taset "
                                      "supports and where to get them.")

    def _connected(self, agent_id):
        self.settings.setValue("chat/agent", agent_id)
        self.refresh_agents()
        index = self.agent.findData(agent_id)
        if index >= 0:
            self.agent.setCurrentIndex(index)
        hub = getattr(self.w, "connections", None)
        if hub:
            hub.refresh_agents()

    def _scope_chosen(self, _):
        from PySide6.QtWidgets import QMessageBox
        from . import governance
        key = self.scope.currentData()
        if key == "all":
            if not governance.chat_private_allowed():
                self.scope.setCurrentIndex(1)
                self._note("Your organization allows chats to read shared memory only.", "Status")
                return
            if self.settings.value("chat/scope_agreed", "") != "1":
                answer = QMessageBox.question(
                    self, "Let chats read all your memory?",
                    "Chats you start here will be able to read everything Taset recorded, including "
                    "sources you have not shared with agents.\n\nThe excerpts an agent reads are sent "
                    "to that agent's provider (for example Anthropic or OpenAI) under your account. "
                    "Agents you run outside Taset still see shared sources only, and every read is logged.\n\n"
                    + OTHER_TOOLS)
                if answer != QMessageBox.StandardButton.Yes:
                    self.scope.setCurrentIndex(1)
                    return
                self.settings.setValue("chat/scope_agreed", "1")
        self.settings.setValue("chat/scope", key)
        if self.chat:
            self._close_chat()
            self._note("Memory access changed. The next message starts a new conversation.")

    def private_count(self):
        try:
            return sum(1 for src in self.w.store.sources() if not src.get("agent"))
        except Exception:
            return 0

    def ask_scope(self, hidden):
        """Asked once, on the first message, when recordings would otherwise be invisible to chat."""
        from PySide6.QtWidgets import QMessageBox
        box = QMessageBox(self)
        box.setWindowTitle("Let chats read your recordings?")
        box.setText(f"{hidden} of your sources are private, including what Taset records. "
                    "With “Shared memory only”, this chat cannot see them.")
        box.setInformativeText(
            "“Read all my memory” lets chats you start here read everything Taset recorded. The excerpts an "
            "agent reads are sent to that agent's provider (for example Anthropic) under your account. "
            "Agents you run outside Taset still see shared sources only, and every read is logged. You can "
            "change this any time with the menu at the top.\n\n" + OTHER_TOOLS)
        all_button = box.addButton("Read all my memory", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Keep shared only", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return box.clickedButton() is all_button

    def _settle_scope(self):
        """First message with private sources and no choice yet: ask, and remember the answer."""
        from . import governance
        if self.settings.value("chat/scope", "") or self.scope.currentData() == "all":
            return
        if not governance.chat_private_allowed():
            return
        hidden = self.private_count()
        if not hidden:
            return
        if self.ask_scope(hidden):
            self.settings.setValue("chat/scope_agreed", "1")
            self.settings.setValue("chat/scope", "all")
            self.scope.setCurrentIndex(0)
            if self.chat and not self.chat.turns:  # a warm start used the old scope
                self._close_chat()
        else:
            self.settings.setValue("chat/scope", "shared")

    def _agent_changed(self, _):
        if self.agent.currentData() == CONNECT:
            self.agent.blockSignals(True)
            index = self.agent.findData(self.settings.value("chat/agent", ""))
            self.agent.setCurrentIndex(max(0, index))
            self.agent.blockSignals(False)
            self.w.go("connections")
            return
        self.settings.setValue("chat/agent", self.agent.currentData())
        if self.chat:
            self._close_chat()
            self._note("Switched agent. The next message starts a new conversation.")

    def _add(self, widget, align=None):
        self.stack.setCurrentIndex(1)
        if align:
            self.thread.insertWidget(self.thread.count() - 1, widget, 0, align)
        else:
            self.thread.insertWidget(self.thread.count() - 1, widget)
        QTimer.singleShot(30, self._scroll_end)
        return widget

    def _scroll_end(self):
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _note(self, text, tone="Meta"):
        d = _ui()
        return self._add(d.text_label(text, tone, 0.88, selectable=True))

    def _user(self, text):
        d = _ui()
        lab = d.text_label(text, "UserMsg", 1.0, selectable=True)
        wide = max(lab.fontMetrics().horizontalAdvance(line) for line in text.splitlines() or [""])
        lab.setWordWrap(True)
        lab.setFixedWidth(min(wide + 32, 620))  # a fixed width lets a long message wrap to its full height
        return self._add(lab, Qt.AlignmentFlag.AlignRight)

    def _agent_label(self):
        lab = QLabel()
        lab.setObjectName("AgentMsg")
        lab.setWordWrap(True)
        lab.setTextFormat(Qt.TextFormat.MarkdownText)
        lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        lab.setOpenExternalLinks(False)
        lab.linkActivated.connect(self._open_link)
        lab.setFont(_ui().font(1.0))
        return self._add(lab)

    def _open_link(self, href):
        if href.startswith("cite:"):
            from .desktop import EvidenceDialog
            EvidenceDialog(self.w, [href[5:]], "Cited evidence").exec()
        else:
            from PySide6.QtGui import QDesktopServices
            from PySide6.QtCore import QUrl
            if href.startswith("https://"):
                QDesktopServices.openUrl(QUrl(href))

    def _render_text(self):
        if self.current_text is not None:
            text, _ = linkify(self.current_raw)
            self.current_text.setText(text)
            self._scroll_end()

    # -- conversation

    def mode(self):
        """The approval mode; an organization can require memory-only chats."""
        from . import governance
        if not governance.chat_tools_allowed():
            return "memory-only"
        return self.approval.currentData()

    def entry(self):
        return acp.entry_for(self.agent.currentData() or "claude", home=self.w.home)

    def new_chat(self):
        if self.busy:
            self.stop()
        self._close_chat()
        self.chat_id = None
        self.events = []
        self.tools, self.current_text, self.current_raw = {}, None, ""
        self.steps = None
        d = _ui()
        d.clear_layout(self.thread)
        self.thread.addStretch(1)
        self.stack.setCurrentIndex(0)
        self.refresh_agents()
        self.input.setFocus()

    def _close_chat(self):
        chat, self.chat = self.chat, None
        if chat:
            threading.Thread(target=chat.close, daemon=True).start()

    def send(self, text=None):
        text = (text if isinstance(text, str) else self.input.toPlainText()).strip()
        if not text or self.busy:
            return
        agent_id = self.agent.currentData()
        if agent_id in (None, CONNECT):
            self._note("Connect an agent first: choose one of the agents found on this Mac, or open Connections.",
                       "Status")
            return
        from . import governance
        try:
            governance.require_client(agent_id if agent_id in governance.CLIENTS else "custom")
        except Exception as exc:
            self._note(str(exc), "Status")
            return
        row = self.available.get(agent_id, {})
        if not row.get("ready"):
            if row.get("method") == "download":
                from . import desktop_agent_ui as ui
                ui.connect(self.w, row, self._connected)
                return
            missing = ", ".join(row.get("missing", [])) or "the agent"
            self._note(f"{row.get('name', 'This agent')} needs {missing} first.", "Status")
            return
        if not self.chat_id:
            self._settle_scope()
        self.input.clear()
        if not self.chat_id:
            self.chat_id = uuid.uuid4().hex
        self._user(text)
        self.events.append({"kind": "user", "text": text})
        self.current_text, self.current_raw = None, ""
        self.steps = None
        self._set_busy(True, "Starting " + self.entry()["name"] + "…" if not self.chat else "Working…")
        chat = self.chat or self._make_chat()
        chat.policy = acp.PermissionPolicy(self.mode())
        context = None
        if not chat.turns:
            private = self.scope.currentData() == "all" and governance.chat_private_allowed()
            attached = acp.attach_context(self.w.store, text, chat.agent["name"], private)
            if attached:
                context, count = attached
                row = ToolRow({"kind": "tool", "id": "attached", "title": "mcp__taset__attached",
                               "status": "completed",
                               "detail": context[:3000]})
                hidden = 0 if private else self.private_count()
                row.title.setText(f"Memory · Attached recent activity and {count} excerpt"
                                  f"{'s' if count != 1 else ''} to your question" +
                                  (f" · {hidden} private source{'s' if hidden != 1 else ''} hidden"
                                   " (Shared memory only)" if hidden else ""))
                self._steps().add(row)
                self.steps.doing("Reading your memory…")
        threading.Thread(target=self._run, args=(chat, text, context), daemon=True).start()

    def _make_chat(self):
        from . import governance
        grant = None
        if self.scope.currentData() == "all" and governance.chat_private_allowed():
            grant = acp.chat_grant(self.w.store)
        self.chat = acp.Chat(
            self.entry(), acp.agent_folder(self.w.home, self.w.workspace),
            [acp.memory_server(self.w.home, self.w.workspace, grant)],
            on_event=self.bridge.event.emit, ask_permission=self._ask,
            policy=acp.PermissionPolicy(self.mode()))
        return self.chat

    def _warm(self):
        """Start the agent while the person is still typing, so the first answer starts sooner."""
        if self.chat or self.busy or not self.input.toPlainText().strip():
            return
        agent_id = self.agent.currentData()
        if agent_id in (None, CONNECT) or not self.available.get(agent_id, {}).get("ready"):
            return
        try:
            chat = self._make_chat()
        except Exception:
            return

        def start():
            try:
                chat.start()
                self.bridge.event.emit({"kind": "started", "info": chat.info})
            except Exception as exc:  # reported when the message is sent
                chat.warm_error = exc
        chat.warming = threading.Thread(target=start, daemon=True)
        chat.warming.start()

    def _run(self, chat, text, context=None):
        try:
            warming = getattr(chat, "warming", None)
            if warming:
                warming.join()
                chat.warming = None
                error = getattr(chat, "warm_error", None)
                if error:
                    chat.warm_error = None
                    raise error
            if not chat.session_id:
                chat.start()
                self.bridge.event.emit({"kind": "started", "info": chat.info})
            self.bridge.finished.emit("done", chat.prompt(text, context=context))
        except acp.NeedsSignIn as exc:
            self.bridge.finished.emit("signin", exc)
        except acp.AcpError as exc:
            if exc.code == acp.AUTH_REQUIRED:
                self.bridge.finished.emit("signin", acp.NeedsSignIn(chat.auth_methods, exc.message))
            else:
                self.bridge.finished.emit("error", exc)
        except Exception as exc:  # shown to the person, never swallowed
            self.bridge.finished.emit("error", exc)

    def _ask(self, tool_call, options):
        holder = {"event": threading.Event(), "choice": None}
        self.waiting.append(holder)
        self.bridge.permission.emit(tool_call, options, holder)
        holder["event"].wait()
        return holder["choice"]

    def stop(self):
        for holder in self.waiting:
            holder["event"].set()
        self.waiting = []
        if self.chat:
            self.chat.cancel()
        self._note("Stopping…")

    def _set_busy(self, busy, text=""):
        d = _ui()
        self.busy = busy
        self.send_button.setText("Stop" if busy else "Send")
        d.restyle(self.send_button, role="quiet" if busy else "primary")
        d.set_chip(self.state_chip, text, "warn" if busy else "muted")
        self.state_chip.setVisible(bool(text))
        self.agent.setEnabled(not busy)

    # -- events from the agent (UI thread)

    def _event(self, event):
        kind = event["kind"]
        if kind == "started":
            info = event.get("info") or {}
            name = info.get("title") or info.get("name") or self.entry()["name"]
            if self.busy:  # a warm start while typing only readies the agent
                self._set_busy(True, f"{name} is working…")
            else:
                self.state_chip.setText(f"{name} ready")
                self.state_chip.setVisible(True)
            return
        if kind in ("user", "done"):
            return
        self.events.append(event)
        if kind == "text":
            if self.current_text is None:
                self.current_text = self._agent_label()
                self.current_raw = ""
            self.current_raw += event.get("text", "")
            self.render_timer.start()
        elif kind == "thought":
            steps = self._steps()
            steps.doing("Thinking…")
            steps.setToolTip((steps.toolTip() + event.get("text", ""))[-2000:])
        elif kind == "tool":
            row = self.tools.get(event["id"])
            if row is None:
                if any(name in (event.get("title") or "") for name in INTERNAL_TOOLS):
                    return
                self.current_text = None
                row = self.tools[event["id"]] = self._steps().add(ToolRow(event))
            else:
                row.update_from(event)
            if row.title.text():
                self.steps.doing(row.title.text().replace("Memory · ", "") + "…")
        elif kind == "plan":
            done = sum(1 for e in event["entries"] if e["status"] == "completed")
            self._steps().doing(f"Plan: {done} of {len(event['entries'])} steps done")
        elif kind == "permission":
            pass

    def _steps(self):
        """This answer's folded steps line, added the first time the agent does something."""
        if self.steps is None:
            self.steps = self._add(Steps())
        return self.steps

    def _permission(self, tool_call, options, holder):
        self.current_text = None
        card = self._add(PermissionCard(tool_call, options, holder))
        card.setMaximumWidth(680)
        self.w.raise_()

    def _finished(self, stage, value):
        self.waiting = []
        if self.steps is not None:
            self.steps.finish()
        self._render_text()
        self.current_text = None
        if stage == "done":
            self._set_busy(False, "")
            if value == "cancelled":
                self._note("Stopped.")
            answer = "".join(e["text"] for e in self.events[self._last_user():] if e["kind"] == "text")
            self._check_citations(answer)
        elif stage == "signin":
            self._set_busy(False, "Sign-in needed")
            self._sign_in_card(value)
        else:
            self._set_busy(False, "")
            self._close_chat()
            self._note(f"{self.entry()['name']} stopped: {value}", "Status")
        self._save()

    def _last_user(self):
        for i in range(len(self.events) - 1, -1, -1):
            if self.events[i]["kind"] == "user":
                return i
        return 0

    def _check_citations(self, answer):
        if not answer:
            return
        result = acp.verify_citations(self.w.store, answer)
        if result["unverified"]:
            n = len(result["unverified"])
            self._note(f"{n} citation{'s' if n != 1 else ''} in this answer {'are' if n != 1 else 'is'} not in your "
                       "shared memory. Treat those statements as unverified.", "Status")
        elif result["verified"]:
            n = len(result["verified"])
            self._note(f"Checked: {'all ' if n > 1 else ''}{n} citation{'s' if n != 1 else ''} found in your memory. "
                       "Click a number to open the evidence.", "Meta")
        else:
            self._note("This answer cites no evidence from your memory.", "Meta")

    def _sign_in_card(self, exc):
        d = _ui()
        entry = self.entry()
        card = d.card("Approval")
        v = QVBoxLayout(card)
        v.setContentsMargins(14, 12, 14, 12)
        v.addWidget(d.text_label(f"Sign in to {entry['name']}", "H3"))
        v.addWidget(d.text_label(
            f"{entry['name']} uses its own account. Taset never sees your password. "
            "After signing in, send your message again.", "Body"))
        row = QHBoxLayout()
        if entry.get("login"):
            from .desktop_agents import run_in_terminal
            row.addWidget(d.button("Open sign-in in Terminal", "primary",
                                   lambda: run_in_terminal(self.w, entry["login"])))
        for method in getattr(exc, "methods", [])[:3]:
            row.addWidget(d.button(method.get("name") or method.get("id"), None,
                                   lambda m=method: self._authenticate(m)))
        row.addStretch(1)
        v.addLayout(row)
        self._add(card)

    def _authenticate(self, method):
        chat = self.chat
        if chat is None or chat.conn is None:
            return self._note("Send your message again to start the agent, then sign in.")
        self._set_busy(True, "Signing in…")

        def work():
            try:
                chat.authenticate(method["id"])
                self.bridge.finished.emit("done", "signed_in")
            except Exception as exc:
                self.bridge.finished.emit("error", exc)
        threading.Thread(target=work, daemon=True).start()

    # -- history

    def _save(self):
        if not self.chat_id or not self.events:
            return
        title = next((e["text"] for e in self.events if e["kind"] == "user"), "Chat")
        try:
            acp.save_chat(self.w.store, self.chat_id, self.agent.currentData() or "", title, self.events)
        except Exception:
            return
        self.recents_changed.emit()

    def show_saved(self, chat_id):
        if self.busy:
            return
        saved = next((c for c in acp.chats(self.w.store, 200) if c["id"] == chat_id), None)
        if not saved:
            return
        self.new_chat()
        self.chat_id = chat_id
        index = self.agent.findData(saved["agent"])
        if index >= 0:
            self.agent.setCurrentIndex(index)
        for event in saved["events"]:
            if event["kind"] == "user":
                if self.steps is not None:
                    self.steps.finish()
                self.steps = None
                self._user(event["text"])
                self.current_text = None
            else:
                self._event(event)
        if self.steps is not None:
            self.steps.finish()
        self._render_text()
        self.events = list(saved["events"])
        self._note("Earlier conversation. A new message continues with a fresh agent session.")
