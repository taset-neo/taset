"""Drive the native widgets through a complete owner-approved publication."""
import os
from pathlib import Path
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from PySide6.QtGui import QAccessible
from PySide6.QtCore import Qt
from taset_neo.desktop import Window, apply_theme
from taset_neo.store import Store


def wait_for(test):
    until = time.monotonic() + 15
    while not test():
        if time.monotonic() >= until:
            raise AssertionError("Window did not reach the expected state")
        QTest.qWait(20)


def run():
    app = QApplication([])
    apply_theme(app)
    with tempfile.TemporaryDirectory() as home:
        store = Store(home, "fixture")
        window = Window(home, "fixture", store)
        from taset_neo.desktop_agents import install
        install(window, home, "fixture")
        window.show()
        try:
            sections = QAccessible.queryAccessibleInterface(window.nav)
            row = sections.child(window.PAGES.index("timeline"))
            assert row.text(QAccessible.Text.Name) == window.LABELS["timeline"]
            action = row.actionInterface()
            assert action.pressAction() in action.actionNames()  # what VoiceOver's VO-Space sends
            action.doAction(action.pressAction())  # Qt presses the button a moment later
            wait_for(lambda: window.pages.currentWidget() is window.timeline)
            assert row.state().checked and not sections.child(0).state().checked
            action.doAction(action.pressAction())  # pressing the selected page keeps it selected
            QTest.qWait(250)
            assert window.pages.currentWidget() is window.timeline and window.nav.button(2).isChecked()
            QTest.keyClick(window.nav.button(2), Qt.Key.Key_Down)  # arrow keys still move between pages
            assert window.nav.currentRow() == 3 and window.pages.currentWidget() is window.memory
            window.go("timeline")
            from taset_neo import __version__
            assert window.about_text().startswith(f"Taset Neo {__version__}")  # testers report this version
            menus = {action.text(): action.menu() for action in window.menuBar().actions()}
            assert "Setup" not in menus  # the old wizard is gone; Help → Get Started… replaces it
            agents = menus["Agents"]
            assert [a.text() for a in agents.actions()] == ["Connect a project…", "All agents…"]
            agents.actions()[1].trigger()
            assert window.nav.currentRow() == window.PAGES.index("connections")
            window.memory.onboard_note.click()
            page = window.sources
            page.note_title.setText("Dispatch note")
            page.note_text.setPlainText("Larch closes Friday")
            page.save_note.click()
            assert len(store.sources()) == 1
            assert not store.search("Larch", agent=True)["items"]
            window.go("memory")
            window.memory.query.setText("Larch")
            window.memory.go.click()
            assert window.memory.hits[0]["text"] == "Larch closes Friday"
            window.memory.prepare.click()
            detail = window.review.detail
            wait_for(lambda: detail.data and detail.data.get("state") == "ready")
            target = Path(detail.data["target"])
            assert not target.exists() and not detail.approve.isEnabled()
            detail.read_check.click()
            detail.approve.click()
            wait_for(lambda: detail.data.get("state") == "applied")
            assert "Larch closes Friday" in target.read_text(encoding="utf-8")
            detail.withdraw.click()
            wait_for(lambda: detail.data.get("state") == "ready")
            assert target.exists()
            detail.read_check.click()
            detail.approve.click()
            wait_for(lambda: detail.data.get("state") == "applied" and not target.exists())
        finally:
            wait_for(lambda: not window.jobs and not window._reads)  # background work done before cleanup
            window.close()


if __name__ == "__main__":
    run()
    print("Native note, citation, private scope, preparation, approval and withdrawal passed.")
