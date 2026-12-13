"""Get started: recording step, permission cards that turn green by themselves, agents found here."""
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from taset_neo import acp, desktop_setup, mac_permissions
from taset_neo.desktop import Window, apply_theme
from taset_neo.desktop_setup import GetStarted, PermissionCard
from taset_neo.store import Store

SHOTS = os.environ.get("TASET_SHOTS")
GRANTED = {"accessibility": False, "screen": False}


def run():
    mac_permissions.status = lambda: dict(GRANTED)
    desktop_setup.perms.status = mac_permissions.status
    opened = []
    desktop_setup.QDesktopServices.openUrl = lambda url: opened.append(url.toString())
    for spec in desktop_setup.PERMISSIONS.values():
        spec["request"] = lambda: False
    app = QApplication([])
    apply_theme(app)
    home = tempfile.mkdtemp()
    store = Store(home, "journey")
    window = Window(home, "journey", store)
    window.resize(1280, 820)
    window.show()
    acp.CATALOG[:] = [{"id": "fake", "name": "Fake agent", "requires": None,
                       "command": [sys.executable, "-c", "pass"], "login": None, "about": "journey"}]
    tour = GetStarted(window)
    tour.show()
    try:
        assert tour.stack.currentIndex() == 0 and not tour.back.isVisible()
        if SHOTS:
            tour.grab().save(os.path.join(SHOTS, "20-get-started.png"))
        assert tour.next.text() == "Get started"
        tour.next.click()
        assert tour.stack.currentIndex() == 1 and tour.skip.isVisible()
        if SHOTS:
            tour.grab().save(os.path.join(SHOTS, "20b-control.png"))
        tour.next.click()
        assert tour.stack.currentIndex() == 2
        cards = tour.findChildren(PermissionCard)
        ax = next(c for c in cards if c.kind == "accessibility")
        sc = next(c for c in cards if c.kind == "screen")
        assert ax.chip.text() == "Not allowed yet" and ax.steps.isVisibleTo(tour)
        assert not sc.isVisibleTo(tour)  # optional, folded until opened
        ax.findChildren(type(tour.next))[0].click()  # "Open Accessibility settings"
        assert opened and "Privacy_Accessibility" in opened[-1], opened
        if SHOTS:
            tour.grab().save(os.path.join(SHOTS, "21-permissions.png"))
        GRANTED["accessibility"] = True
        QTest.qWait(1300)
        assert ax.chip.text() == "Allowed" and not ax.steps.isVisibleTo(tour), ax.chip.text()
        assert not desktop_setup.needs_permission()
        tour.next.click()
        assert tour.stack.currentIndex() == 3 and tour.next.text() == "Finish"
        QTest.qWait(300)  # let the agent rows lay out before the picture
        assert tour.agent_list.count() >= 1
        if SHOTS:
            tour.grab().save(os.path.join(SHOTS, "22-agents.png"))
        tour.next.click()
        assert not tour.isVisible() and window.pages.currentWidget() is window.today
        print("setup journey ok")
    finally:
        window.close()
        store.db.close()


if __name__ == "__main__":
    run()
