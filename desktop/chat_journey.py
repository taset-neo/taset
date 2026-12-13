"""Drive the Chat page with a fake ACP agent: starters, streaming, memory tool, permission, citations, history."""
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from taset_neo import acp, agentkit
from taset_neo.desktop import Window, apply_theme
from taset_neo.desktop_chat import PermissionCard, ToolRow

FAKE = str(Path(__file__).resolve().parents[1] / "tests" / "fake_acp_agent.py")
SHOTS = os.environ.get("TASET_SHOTS")


def wait_for(test, seconds=30):
    until = time.monotonic() + seconds
    while not test():
        if time.monotonic() >= until:
            raise AssertionError("Chat did not reach the expected state")
        QTest.qWait(25)


def use_fake(window, mode):
    os.environ["FAKE_ACP"] = mode
    acp.CATALOG[:] = [e for e in acp.CATALOG if e["id"] != "fake"]
    acp.CATALOG.insert(0, {"id": "fake", "name": "Fake agent", "requires": None,
                           "command": [sys.executable, FAKE], "login": None, "about": "journey"})
    window.chat.refresh_agents()
    window.chat.agent.setCurrentIndex(window.chat.agent.findData("fake"))


def run():
    app = QApplication([])
    apply_theme(app)
    home = tempfile.mkdtemp()
    store = agentkit.demo_store(home)
    ref = store.search("March", agent=True)["items"][0]["citation"]
    os.environ["FAKE_REF"] = ref
    window = Window(home, agentkit.DEMO_WORKSPACE, store)
    window.resize(1280, 820)
    window.show()
    try:
        assert window.PAGES[:2] == ("today", "chat") and window.pages.currentWidget() is window.today
        window.go("chat")
        assert window.pages.currentWidget() is window.chat
        assert window.chat.stack.currentIndex() == 0 and len(window.chat.starters) == 6
        assert window.recents.item(0).text() == "No chats yet"
        if SHOTS:
            window.grab().save(os.path.join(SHOTS, "09-chat-start.png"))

        # The first message asks once whether chats may read private sources; the answer is kept.
        asked = []
        window.chat.settings.remove("chat/scope")
        window.chat.ask_scope = lambda hidden: asked.append(hidden) or False
        # A starter card sends its prompt; the memory tool is allowed without asking.
        use_fake(window, "ok")
        window.chat.starters[0].click()
        wait_for(lambda: not window.chat.busy and window.chat.events and window.chat.events[-1]["kind"] != "user")
        rows = window.chat.findChildren(ToolRow)
        assert rows and rows[0].title.text().startswith("Memory · ") and rows[0].state.text() == "Done"
        assert rows[0].title.text().startswith("Memory · Attached recent activity")  # prefetched context
        assert len(asked) == 1 and asked[0] > 0, asked
        assert "private source" in rows[0].title.text() and window.chat.scope.currentData() == "shared"
        answer = "".join(e["text"] for e in window.chat.events if e["kind"] == "text")
        assert f"[{ref}]" in answer, answer
        from taset_neo.desktop_chat import Steps
        steps = window.chat.findChildren(Steps)
        assert steps and not steps[0].working and not steps[0].body.isVisible(), "steps stay folded after the answer"
        assert steps[0].head.text().startswith("Used your memory"), steps[0].head.text()
        assert not rows[0].state.isVisible()  # a step that worked carries no badge
        rendered = window.chat.current_raw or answer
        assert "March 12" in rendered
        assert window.recents.count() == 1 and window.recents.item(0).text().startswith("Recap my day")
        if SHOTS:
            window.grab().save(os.path.join(SHOTS, "10-chat-answer.png"))

        # A shell action waits for the person; rejecting it keeps it from running.
        window.chat.new_chat()
        use_fake(window, "shell")
        assert len(asked) == 1  # not asked again
        window.chat.input.setPlainText("Clean the build folder")
        assert window.chat.chat is not None and window.chat.chat.warming is not None  # warm start while typing
        assert not window.chat.busy
        window.chat.send()
        wait_for(lambda: window.chat.findChildren(PermissionCard))
        card = window.chat.findChildren(PermissionCard)[0]
        assert "rm -rf build" in " ".join(lab.text() for lab in card.findChildren(type(card.result)))
        reject = next(b for b in card.buttons if b.text() == "Reject")
        reject.click()
        wait_for(lambda: not window.chat.busy)
        assert "not allowed" in "".join(e["text"] for e in window.chat.events if e["kind"] == "text")
        if SHOTS:
            window.grab().save(os.path.join(SHOTS, "11-chat-permission.png"))
        assert window.recents.count() == 2

        # History reopens a saved conversation without starting an agent.
        window.recents.item(1).setSelected(True)
        window._open_recent(window.recents.item(1))
        assert window.chat.chat is None and window.chat.stack.currentIndex() == 1
        assert any(e["kind"] == "user" and e["text"].startswith("Recap my day") for e in window.chat.events)

        # An agent that needs sign-in shows a sign-in card instead of an error.
        window.chat.new_chat()
        use_fake(window, "auth")
        window.chat.send("hello")
        wait_for(lambda: not window.chat.busy)
        assert window.chat.state_chip.text() == "Sign-in needed"
        print("chat journey ok")
    finally:
        window.chat.new_chat()
        window.close()
        store.db.close()


if __name__ == "__main__":
    run()
