import json
import shlex
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from taset_neo import connect

HOME = "/tmp/my home"


def proc(code=0, out="", err=""):
    return SimpleNamespace(returncode=code, stdout=out, stderr=err)


class Runner:
    def __init__(self, lookup):
        self.lookup = lookup
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        return self.lookup if cmd[2] == "get" else proc()

    def added(self):
        return [c for c in self.calls if c[2] == "add"]


def run_register(client, lookup):
    runner = Runner(lookup)
    with patch.object(connect.subprocess, "run", runner), \
            patch.object(connect, "find_cli", return_value=f"/fixture/bin/{client}"):
        return connect.register(client, HOME, "w"), runner


def name_for(client):
    return connect.register(client, HOME, "w", show=True)["name"]


class ConnectTests(unittest.TestCase):
    def test_claude_existing_never_overwritten_or_claimed_equal(self):
        out = (name_for("claude") + ":\n  Command: " + connect.sys.executable + "\n"
               "  Args: -m taset_neo.cli --home /tmp/my home --workspace w mcp\n")
        res, runner = run_register("claude", proc(0, out))
        self.assertNotIn("connected", res["status"])
        self.assertIn("verify", res)
        self.assertEqual(runner.added(), [])

    def test_claude_missing_registers_with_spaced_path(self):
        err = "No MCP server named '" + name_for("claude") + "'"
        res, runner = run_register("claude", proc(1, "", err))
        self.assertEqual(res["status"], "registered")
        self.assertIn(str(Path(HOME).resolve()), runner.added()[0])

    def test_show_quotes_spaced_path(self):
        cmd = connect.register("claude", HOME, "w", show=True)["command"]
        self.assertIn(str(Path(HOME).resolve()), shlex.split(cmd))

    def test_claude_is_connected_for_every_folder(self):
        # A friend asked Claude in another folder and it had never heard of Taset: local scope was one folder only.
        words = shlex.split(connect.register("claude", HOME, "w", show=True)["command"])
        self.assertEqual(["--scope", "user"], words[3:5])

    def test_codex_structural_match_and_mismatch(self):
        args = ["-m", "taset_neo.cli", "--home", str(Path(HOME).resolve()),
                "--workspace", "w", "mcp"]
        transport = {"type": "stdio", "command": connect.sys.executable, "args": args}
        res, runner = run_register("codex", proc(0, json.dumps({"transport": transport})))
        self.assertEqual(res["status"], "already connected")
        self.assertEqual(runner.added(), [])
        transport = dict(transport, args=args[:-1])
        with self.assertRaises(ValueError):
            run_register("codex", proc(0, json.dumps({"transport": transport})))

    def test_unreadable_config_fails(self):
        with self.assertRaises(ValueError):
            run_register("claude", proc(1, "", "boom"))


if __name__ == "__main__":
    unittest.main()


class InspectTests(unittest.TestCase):
    def inspect(self, client, lookup, probe_result=None, which="/usr/bin/x"):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[-1] == "--version":
                return proc(0, "9.9.9 (fixture)\n")
            return lookup

        ok = probe_result or {"ok": True, "tools": ["context_search"], "ms": 5}
        with patch.object(connect, "find_cli", return_value=which):
            return connect.inspect(client, HOME, "w", run=run, check_server=lambda server: ok), calls

    def test_codex_connected_when_command_matches(self):
        server = connect.server_command(HOME, "w")[1]
        config = {"enabled": True, "transport": {"type": "stdio", "command": server[0], "args": server[1:]}}
        result, calls = self.inspect("codex", proc(0, json.dumps(config)))
        self.assertEqual("connected", result["registration"]["state"])
        self.assertEqual("9.9.9 (fixture)", result["cli"]["version"])
        self.assertIn("Ready.", result["next_step"])
        self.assertFalse([c for c in calls if "add" in c or "remove" in c])

    def test_codex_different_is_never_called_connected(self):
        config = {"enabled": True, "transport": {"type": "stdio", "command": "other", "args": []}}
        result, _ = self.inspect("codex", proc(0, json.dumps(config)))
        self.assertEqual("different", result["registration"]["state"])
        self.assertIn("Remove it", result["next_step"])

    def test_claude_is_present_not_verified_and_missing_is_not_folder_scoped(self):
        result, _ = self.inspect("claude", proc(0, "some text"))
        self.assertEqual("present", result["registration"]["state"])
        self.assertIn("confirm with", result["registration"]["detail"])
        err = "No MCP server named '" + name_for("claude") + "'"
        result, _ = self.inspect("claude", proc(1, "", err))
        self.assertEqual("missing", result["registration"]["state"])
        self.assertNotIn("project folder", result["registration"]["detail"])
        self.assertNotIn("project folder", result["next_step"])

    def test_missing_cli_and_server_failure_have_their_own_steps(self):
        result, calls = self.inspect("codex", proc(), which=None)
        self.assertEqual("cli missing", result["registration"]["state"])
        self.assertEqual([], calls)
        self.assertIn("Install Codex", result["next_step"])
        result, _ = self.inspect("codex", proc(1, "", "boom"), {"ok": False, "error": "x"})
        self.assertIn("did not start", result["next_step"])

    def test_unreadable_answer_is_unknown_not_a_guess(self):
        result, _ = self.inspect("claude", proc(3, "", "permission denied"))
        self.assertEqual("unknown", result["registration"]["state"])
        self.assertIn("claude mcp get", result["next_step"])

    def test_shared_source_count_and_real_server_probe(self):
        import tempfile
        from taset_neo.store import Store
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp, "w")
            store.ingest("a", [{"text": "alpha beta", "locator": "x"}], "a", True, "note")
            store.ingest("b", [{"text": "gamma delta", "locator": "x"}], "b", False, "note")
            store.db.close()
            real = connect.probe(connect.server_command(tmp, "w")[1])
            self.assertTrue(real["ok"], real)
            self.assertTrue({"context_search", "evidence_read", "timeline_day", "recap_day",
                             "evidence_around"} <= set(real["tools"]))
            store = Store(tmp, "w")
            with patch.object(connect, "find_cli", return_value=None):
                result = connect.inspect("codex", tmp, "w", store=store, check_server=None)
            store.db.close()
        self.assertEqual((1, 2), (result["shared_sources"], result["total_sources"]))

    def test_probe_reports_a_server_that_cannot_start(self):
        result = connect.probe(["/nonexistent/server"], timeout=5)
        self.assertFalse(result["ok"])
        self.assertTrue(result["error"])


class PackagedPaths(unittest.TestCase):
    def test_desktop_and_cli_name_the_same_server_command(self):
        suffix = ".exe" if connect.os.name == "nt" else ""
        for running in ("Taset Neo", "taset-cli"):
            fake = Path("/opt/Taset Neo") / (running + suffix)
            with patch.object(connect.sys, "executable", str(fake)), \
                    patch.object(connect.sys, "frozen", True, create=True):
                name, server = connect.server_command(HOME, "w")
            self.assertEqual(str(fake.with_name("taset-cli" + suffix)), server[0])
            self.assertEqual("mcp", server[-1])
