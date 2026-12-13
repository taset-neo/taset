"""Screenshot tour of every page with simulated data, for design and usability reviews.

    python neo/desktop/tour.py OUTPUT_DIR
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from taset_neo import acp, audit, recorder, simulate
from taset_neo.desktop import Window, apply_theme
from taset_neo.store import Store

FAKE = str(Path(__file__).resolve().parents[1] / "tests" / "fake_acp_agent.py")


def run(out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    apply_theme(app)
    home = tempfile.mkdtemp()
    store = Store(home, "sim")
    simulate.run(store, "support", days=10)
    recorder.configure(store, on=True, consent=recorder.scope_text(store))
    hit = store.search("login loop")["items"][0]
    from taset_neo.web import action
    src = next(x for x in store.sources() if x["id"] == hit["citation"].split(".")[0])
    action(store, {"op": "grant", "source": src["id"], "revision": src["revision"], "audience": "agent"})
    ref = store.search("login loop", agent=True)["items"][0]["citation"]
    audit.record(store, "claude-code 2.1.330", "context_packet", {"queries": ["login loop"]}, {"c": ref})
    window = Window(home, "sim", store)
    window.resize(1360, 900)
    window.show()
    shots = []

    def shot(name):
        QTest.qWait(250)
        path = out / f"{len(shots) + 1:02d}-{name}.png"
        window.grab().save(str(path))
        shots.append(path.name)

    for page in ("today", "chat"):
        window.go(page)
        shot(page)
    os.environ["FAKE_ACP"] = "ok"
    os.environ["FAKE_REF"] = ref
    acp.CATALOG.insert(0, {"id": "fake", "name": "Claude Code (demo)", "requires": None,
                           "command": [sys.executable, FAKE], "login": None, "about": "tour"})
    window.chat.refresh_agents()
    window.chat.agent.setCurrentIndex(0)
    window.chat.send("Which customers reported the SSO login loop this week, and who owns follow-up?")
    for _ in range(400):
        QTest.qWait(25)
        if not window.chat.busy and window.chat.events and window.chat.events[-1]["kind"] != "user":
            break
    shot("chat-answer")
    for page in ("timeline", "memory", "sources", "review", "connections", "controls"):
        window.go(page)
        if page == "memory":
            window.memory.query.setText("login loop")
            window.memory.go.click()
        shot(page)
    window.chat.new_chat()
    window.close()
    store.db.close()
    print("\n".join(shots))


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else "tour")
