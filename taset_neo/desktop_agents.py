"""Native agent setup menu, launching the co-installed console without blocking Qt."""
import os
from pathlib import Path
import json
import sys
import shlex
import shutil
import subprocess

from PySide6.QtCore import QProcess, QProcessEnvironment
from PySide6.QtWidgets import QFileDialog, QMessageBox


def find_command(name):
    """Where a command lives for this person, or None. Looks where their shell does and in the usual CLI folders."""
    if os.sep in name:
        return name if os.path.exists(name) else None
    from . import connect
    return connect.find_cli(name, connect.cli_environment())


def command_missing(window, name):
    """Say plainly that an agent's command line is not on this Mac, instead of opening Terminal to an error."""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    from . import connect
    title = connect.TITLES.get(name, name)
    box = QMessageBox(window)
    box.setIcon(QMessageBox.Icon.Information)
    box.setWindowTitle(f"{title} is not installed")
    box.setText(f"Taset could not find the “{name}” command on this Mac.")
    box.setInformativeText(
        f"Signing in is done by {title}'s own command line, so it has to be installed first. "
        "Install it, then choose Sign in again."
        + ("" if name in connect.DOCS else f" Look for the install steps on {title}'s own site."))
    guide = box.addButton("Open the install guide", QMessageBox.ButtonRole.AcceptRole) if name in connect.DOCS else None
    box.addButton(QMessageBox.StandardButton.Close)
    box.exec()
    if guide is not None and box.clickedButton() is guide:
        QDesktopServices.openUrl(QUrl(connect.DOCS[name]))


def run_in_terminal(window, words, project=None):
    """Open the user's terminal running one command (an agent's own sign-in, for example)."""
    try:
        if sys.platform == "darwin":
            # Terminal's shell may not have the folder the command is in on its PATH (or the command may not be
            # installed at all), which shows as "command not found". Find it first and run it by its full path.
            found = find_command(words[0])
            if not found:
                return command_missing(window, words[0])
            command = shlex.join([found, *words[1:]])
            if project:
                command = "cd " + shlex.quote(project) + " && " + command
            # Pass the shell command as an argument, independent of AppleScript syntax.
            script = ('on run argv\n'
                      'tell application "Terminal"\nactivate\ndo script (item 1 of argv)\n'
                      'end tell\nend run')
            subprocess.run(["/usr/bin/osascript", "-e", script, command], check=True,
                           capture_output=True, timeout=30)
        elif os.name == "nt":
            subprocess.Popen([os.environ["COMSPEC"], "/d", "/k", *words],
                             cwd=project, creationflags=subprocess.CREATE_NEW_CONSOLE)
        else:
            QMessageBox.information(window, "Agent command", shlex.join(words))
    except (OSError, subprocess.SubprocessError) as exc:
        QMessageBox.warning(window, "Open your terminal", f"Run {shlex.join(words)} in your terminal.\n\n{exc}")


def install(window, home, workspace):
    if sys.platform in ("darwin", "win32"):
        from .desktop_capture import MeetingDialog
        menu = window.menuBar().addMenu("Capture")
        menu.addAction("Record a meeting…", lambda: MeetingDialog(window, home, workspace).exec())
    from .desktop_traces import install as install_traces
    install_traces(window)
    menu = window.menuBar().addMenu("Agents")
    jobs = set()
    connecting = set()

    def connect(client):
        if client in connecting:
            return
        project = None
        if client == "claude":
            project = QFileDialog.getExistingDirectory(window, "Choose the Claude Code project")
            if not project:
                return
        process = QProcess(window)
        if sys.platform == "darwin":
            env = QProcessEnvironment.systemEnvironment()
            extra = [Path.home() / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
            node_bins = (Path.home() / ".nvm/versions/node").glob("v*/bin")
            extra.extend(sorted(node_bins, key=lambda p: p.stat().st_mtime, reverse=True))
            env.insert("PATH", os.pathsep.join([env.value("PATH"), *map(str, extra)]))
            process.setProcessEnvironment(env)
        if project:
            process.setWorkingDirectory(project)
        if getattr(sys, "frozen", False):
            suffix = ".exe" if os.name == "nt" else ""
            executable = Path(sys.executable).with_name("taset-cli" + suffix)
            command = [str(executable)]
        else:
            command = [sys.executable, "-m", "taset_neo.cli"]
        command.extend(["--home", str(home), "--workspace", workspace, "connect", client])
        jobs.add(process)
        connecting.add(client)
        title = "Claude Code" if client == "claude" else "Codex"
        def finish(*unused):
            if process not in jobs:
                return
            jobs.remove(process)
            connecting.discard(client)
            stdout = bytes(process.readAllStandardOutput()).decode(errors="replace")
            stderr = bytes(process.readAllStandardError()).decode(errors="replace")
            if process.exitCode() or not stdout.strip():
                QMessageBox.warning(window, title, stderr.strip() or process.errorString())
            else:
                try:
                    result = json.loads(stdout)
                    message = f"{result['name']} · {result['status']}"
                    if result.get("verify"):
                        message += "\n\n" + result["verify"]
                    else:
                        message += "\n\nOpen a fresh agent session to use this workspace."
                except (ValueError, KeyError):
                    message = stdout.strip()
                QMessageBox.information(window, title, message)
            process.deleteLater()
        process.finished.connect(finish)
        process.errorOccurred.connect(finish)
        process.start(command[0], command[1:])

    def terminal(client, login):
        project = None
        if not login:
            project = QFileDialog.getExistingDirectory(window, "Choose the project for this agent session")
            if not project:
                return
        words = [client]
        if login:
            words += ["auth", "login"] if client == "claude" else ["login"]
        run_in_terminal(window, words, project)

    def inspect_connections():
        from .desktop_connections import ConnectionsDialog
        window.connections = ConnectionsDialog(window, connect, terminal)  # keep it alive while shown
        window.connections.exec()

    window.inspect_connections = inspect_connections
    menu.addAction("Connect a project…", inspect_connections)
    menu.addAction("All agents…", lambda: window.go("connections"))
