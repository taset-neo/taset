"""The sign-in button never opens Terminal on a command that is not there."""
import sys
import unittest
from unittest import mock

from taset_neo import desktop_agents


@unittest.skipUnless(sys.platform == "darwin", "Terminal launch is macOS only")
class TerminalLaunch(unittest.TestCase):
    def test_missing_command_explains_and_runs_nothing(self):
        with mock.patch.object(desktop_agents, "find_command", return_value=None), \
                mock.patch.object(desktop_agents, "command_missing") as missing, \
                mock.patch.object(desktop_agents.subprocess, "run") as run:
            desktop_agents.run_in_terminal(None, ["claude", "auth", "login"])
        missing.assert_called_once_with(None, "claude")
        run.assert_not_called()

    def test_found_command_runs_by_full_path(self):
        with mock.patch.object(desktop_agents, "find_command", return_value="/Users/a b/.local/bin/claude"), \
                mock.patch.object(desktop_agents.subprocess, "run") as run:
            desktop_agents.run_in_terminal(None, ["claude", "auth", "login"], project="/tmp/my project")
        command = run.call_args.args[0][-1]
        self.assertEqual(command, "cd '/tmp/my project' && '/Users/a b/.local/bin/claude' auth login")

    def test_find_command_uses_cli_folders_not_only_the_app_path(self):
        with mock.patch("taset_neo.connect.cli_environment", return_value={"PATH": "/nowhere"}):
            self.assertIsNone(desktop_agents.find_command("claude"))
        self.assertIsNone(desktop_agents.find_command("/no/such/claude"))


class AppCopies(unittest.TestCase):
    """Someone who uses Claude Code only inside the Claude desktop app still has a usable command line."""

    @unittest.skipIf(sys.platform == "win32", "the Claude app keeps this copy on a Mac only")
    def test_newest_desktop_copy_is_found(self):
        import os, tempfile, time
        from pathlib import Path
        from taset_neo import connect
        with tempfile.TemporaryDirectory() as home:
            made = []
            for i, version in enumerate(["2.1.300", "2.1.335"]):
                folder = Path(home, "Library/Application Support/Claude/claude-code", version, "abc", "claude.app/Contents/MacOS")
                folder.mkdir(parents=True)
                program = folder / "claude"
                program.write_text("#!/bin/sh\n")
                program.chmod(0o755)
                os.utime(program, (time.time() + i * 100,) * 2)
                made.append(folder)
            self.assertEqual(connect.app_copies(home), [made[1], made[0]])
            with mock.patch.object(connect, "shell_path", return_value=""), \
                    mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}), \
                    mock.patch.object(connect.Path, "home", return_value=Path(home)):
                env = connect.cli_environment()
                self.assertEqual(connect.find_cli("claude", env), str(made[1] / "claude"))

    def test_register_says_when_nothing_is_installed(self):
        from taset_neo import connect
        with mock.patch.object(connect, "find_cli", return_value=None), \
                mock.patch("taset_neo.governance.require_client"):
            with self.assertRaisesRegex(ValueError, "was not found on this computer"):
                connect.register("claude", "/tmp/taset-home", "w")


if __name__ == "__main__":
    unittest.main()
