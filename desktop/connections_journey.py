"""Native journey: inspect agent connections with a real server probe and faked agent CLIs."""
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from taset_neo import connect, desktop_connections
from taset_neo.desktop import Window, apply_theme
from taset_neo.desktop_agents import install
from taset_neo.store import Store


def wait_for(test, what):
    until = time.monotonic() + 30
    while not test():
        if time.monotonic() >= until:
            raise AssertionError("did not reach: " + what)
        QTest.qWait(30)


def fake_run(home, workspace):
    server = connect.server_command(home, workspace)[1]
    codex = {"enabled": True, "transport": {"type": "stdio", "command": server[0], "args": server[1:]}}

    def run(cmd, **_kw):
        if cmd[-1] == "--version":
            return SimpleNamespace(returncode=0, stdout="1.2.3 (fixture)\n", stderr="")
        if cmd[0].endswith("codex"):
            return SimpleNamespace(returncode=0, stdout=json.dumps(codex), stderr="")
        name = connect.server_command(home, workspace)[0]
        return SimpleNamespace(returncode=1, stdout="", stderr=f"No MCP server named '{name}'")
    return run


def run(shots=None):
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    with tempfile.TemporaryDirectory() as home:
        store = Store(home, "conn")
        store.ingest("Shared note", [{"text": "alpha beta", "locator": "n"}], "a", True, "note")
        store.ingest("Private note", [{"text": "gamma delta", "locator": "n"}], "b", False, "note")
        window = Window(home, "conn", store)
        install(window, home, "conn")
        window.resize(1180, 780)
        window.show()
        try:
            runner = fake_run(home, "conn")
            real = connect.inspect

            def inspect(client, h, w, cwd=None, **kw):
                return real(client, h, w, cwd=cwd, run=runner, **kw)

            with patch.object(connect, "find_cli", side_effect=lambda c, env: f"/fixture/bin/{c}"), \
                    patch.object(desktop_connections.connector, "inspect", inspect), \
                    patch.object(QDialog, "exec", lambda self: self.show() or 0):
                agents = next(a.menu() for a in window.menuBar().actions() if a.text() == "Agents")
                assert "Connect a project…" in [a.text() for a in agents.actions()]
                window.controls.inspect.click()
                dialog = window.findChild(desktop_connections.ConnectionsDialog)
                wait_for(lambda: hasattr(dialog, "results") or "could not run" in dialog.status.text(), "inspection results")
                assert hasattr(dialog, "results"), dialog.status.text()
                by = {r["client"]: r for r in dialog.results}
                assert by["codex"]["registration"]["state"] == "connected"
                assert by["claude"]["registration"]["state"] == "missing"
                assert by["codex"]["server"]["ok"] and "context_search" in by["codex"]["server"]["tools"]
                assert (by["codex"]["shared_sources"], by["codex"]["total_sources"]) == (1, 2)
                assert "1 of 2 sources shared" in dialog.sharing.text()
                assert "Ready for Codex" in dialog.status.text()
                assert by["claude"]["next_step"] == "Choose Connect this workspace."  # every folder, none to pick
                dialog.copy_command(by["claude"])
                from PySide6.QtGui import QGuiApplication
                assert "mcp add" in QGuiApplication.clipboard().text()
                # Live check: the demo runs once through a fake agent that really calls the memory server's
                # audit path, and the verdict names the tool and verified citations.
                from taset_neo import agentkit, audit

                def fake_agent(command, **_kw):
                    demo = Store(home, agentkit.DEMO_WORKSPACE)
                    try:
                        hit = demo.search("Atlas launch", agent=True)["items"][0]
                        audit.record(demo, "fixture-agent", "context_packet", {"queries": ["Atlas"]}, {"items": [hit]})
                    finally:
                        demo.db.close()
                    return SimpleNamespace(returncode=0, stdout=json.dumps(
                        {"result": f"March 12, for legal review [{hit['citation']}]"}), stderr="")

                with patch.object(agentkit, "find_cli", lambda c, env: f"/fixture/bin/{c}"), \
                        patch.object(desktop_connections, "live_check",
                                  lambda h, w, c, q=None, p=None: agentkit.demo(h, c, run=fake_agent)):
                    dialog.live("claude")
                    label = dialog.test_labels["claude"]
                    wait_for(lambda: label.text().startswith(("Passed", "Did not", "The check")), "live check")
                assert label.text().startswith("Passed"), label.text()
                assert "context_packet" in label.text() and "private demo note stayed hidden" in label.text()
                if shots:
                    QTest.qWait(100)
                    dialog.grab().save(str(Path(shots) / "07-connections.png"))
                dialog.close()
            # Privacy and access report from Controls lists the agent read and the storage facts.
            from taset_neo import agentkit as kit
            from taset_neo.desktop_trust import TrustDialog
            kit.brief(store, ["alpha"])
            with patch.object(QDialog, "exec", lambda self: self.show() or 0):
                window.controls.trust.click()
                report = window.findChild(TrustDialog)
                text = report.view.toPlainText()
                assert "Where data is stored" in text and "1 of 2 sources shared" in text, text[:400]
                assert "terminal brief" in text and "Recent agent activity" in text, text[-600:]
                if shots:
                    report.grab().save(str(Path(shots) / "08-privacy-report.png"))
                report.close()
        finally:
            window.close()


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else None)
    print("Native connection inspection (real server probe, faked agent CLIs) passed.")
