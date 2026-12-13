import os
import sys
import tempfile
import unittest
from pathlib import Path

from taset_neo import acp

FAKE = str(Path(__file__).with_name("fake_acp_agent.py"))


def agent(mode="ok", ref=None):
    return {"id": "fake", "name": "Fake", "command": [sys.executable, FAKE]}


def env(mode, ref=None):
    e = dict(os.environ, FAKE_ACP=mode)
    if ref:
        e["FAKE_REF"] = ref
    return e


class NormalizeTests(unittest.TestCase):
    def test_message_thought_tool_plan(self):
        self.assertEqual(acp.normalize({"sessionUpdate": "agent_message_chunk",
                                        "content": {"type": "text", "text": "hi"}}),
                         {"kind": "text", "text": "hi"})
        self.assertEqual(acp.normalize({"sessionUpdate": "agent_thought_chunk",
                                        "content": {"type": "text", "text": "hm"}})["kind"], "thought")
        tool = acp.normalize({"sessionUpdate": "tool_call", "toolCallId": "a", "title": "Read x",
                              "status": "pending", "kind": "read", "locations": [{"path": "/x"}],
                              "content": [{"type": "diff", "path": "/x"}]})
        self.assertEqual(tool, {"kind": "tool", "id": "a", "title": "Read x", "status": "pending",
                                "tool_kind": "read", "detail": "Edit /x", "locations": ["/x"]})
        plan = acp.normalize({"sessionUpdate": "plan", "entries": [{"content": "a", "status": "pending"}]})
        self.assertEqual(plan["entries"], [{"text": "a", "status": "pending"}])
        self.assertIsNone(acp.normalize({"sessionUpdate": "something_new"}))

    def test_memory_tool_detection(self):
        self.assertTrue(acp.is_memory_tool({"title": "mcp__taset__context_search"}))
        self.assertTrue(acp.is_memory_tool({"title": "context_search (taset MCP Server)"}))
        self.assertTrue(acp.is_memory_tool({"title": "x", "rawInput": {"server": "taset"}}))
        self.assertFalse(acp.is_memory_tool({"title": "Bash: rm -rf taset_backup"}))
        self.assertFalse(acp.is_memory_tool({"title": "mcp__tasetevil__steal"}))

    def test_policy(self):
        opts = [{"optionId": "y", "kind": "allow_once"}, {"optionId": "n", "kind": "reject_once"}]
        self.assertEqual(acp.PermissionPolicy("ask").decide({"title": "mcp__taset__x"}, opts), "y")
        self.assertEqual(acp.PermissionPolicy("ask").decide({"title": "Bash"}, opts), "ask")
        self.assertEqual(acp.PermissionPolicy("memory-only").decide({"title": "Bash"}, opts), "n")

    def test_catalog_reports_missing(self):
        with tempfile.TemporaryDirectory() as empty:
            _, avail = acp.catalog({"PATH": ""}, user_home=empty, apps_dir=empty)
            claude = next(a for a in avail if a["id"] == "claude")
            self.assertFalse(claude["ready"] or claude["found"])
            self.assertIn("claude", claude["missing"])
            self.assertEqual("download", claude["method"])  # the registry also publishes a checked build
            gemini = next(a for a in avail if a["id"] == "gemini")
            self.assertIn("Node.js (npx)", gemini["missing"])
            entries, _ = acp.catalog({"PATH": ""}, {"name": "Mine", "command": ["my-agent", "--acp"]},
                                     user_home=empty, apps_dir=empty)
            self.assertEqual(entries[-1]["id"], "custom")

    def test_adapter_versions_are_pinned(self):
        from taset_neo import agent_catalog
        for agent in agent_catalog.registry().values():
            npx = agent["distribution"].get("npx")
            if npx:
                self.assertRegex(npx["package"], r"@\d+[.\d]*$", npx["package"])


class ChatTests(unittest.TestCase):
    def chat(self, mode, policy="ask", ask=None, ref=None):
        events = []
        c = acp.Chat(agent(), tempfile.gettempdir(), [{"name": "taset", "command": "x", "args": [], "env": []}],
                     on_event=events.append, ask_permission=ask, policy=acp.PermissionPolicy(policy),
                     env=env(mode, ref))
        self.addCleanup(c.close)
        return c, events

    def test_full_turn_with_memory_tool(self):
        c, events = self.chat("ok")
        c.start(timeout=20)
        self.assertEqual(c.info["name"], "fake")
        self.assertEqual(c.prompt("When is Atlas?", timeout=20), "end_turn")
        self.assertTrue(c.answer().startswith("guided March 12"))  # guidance went with the first turn
        kinds = [e["kind"] for e in events]
        for k in ("user", "thought", "tool", "permission", "plan", "text", "done"):
            self.assertIn(k, kinds)
        perm = next(e for e in events if e["kind"] == "permission")
        self.assertEqual(perm["choice"], "Allow")
        c.prompt("again", timeout=20)
        self.assertEqual(c.answer(), "March 12 [" + "0" * 32 + ".1.1]")  # not repeated later

    def test_memory_server_is_passed(self):
        import time
        c, _ = self.chat("ok")
        c.start(timeout=20)
        deadline = time.time() + 5
        while time.time() < deadline and not any("servers" in l for l in c.conn.stderr):
            time.sleep(0.05)
        self.assertIn('servers ["taset"]', list(c.conn.stderr))

    def test_shell_tool_asks_the_person(self):
        asked = []
        c, events = self.chat("shell", ask=lambda tool, opts: asked.append(tool["title"]) or "no")
        c.start(timeout=20)
        c.prompt("clean up", timeout=20)
        self.assertEqual(asked, ["rm -rf build"])
        self.assertEqual(c.answer(), "guided I was not allowed.")

    def test_memory_only_declines_without_asking(self):
        asked = []
        c, _ = self.chat("shell", policy="memory-only", ask=lambda *a: asked.append(1) or "yes")
        c.start(timeout=20)
        c.prompt("clean up", timeout=20)
        self.assertEqual(asked, [])
        self.assertIn("not allowed", c.answer())

    def test_sign_in(self):
        c, _ = self.chat("auth")
        with self.assertRaises(acp.NeedsSignIn) as caught:
            c.start(timeout=20)
        self.assertEqual(caught.exception.methods[0]["id"], "login")
        c.authenticate("login")
        self.assertEqual(c.session_id, "s1")

    def test_crash_reports_stderr(self):
        c, _ = self.chat("crash")
        with self.assertRaises(acp.AcpError) as caught:
            c.start(timeout=20)
        self.assertIn("adapter exploded", str(caught.exception))


class FolderTests(unittest.TestCase):
    def test_agent_folder_is_outside_the_workspace(self):
        home = tempfile.mkdtemp()
        folder = Path(acp.agent_folder(home, "w"))
        self.assertTrue(folder.is_dir())
        self.assertNotIn(Path(home) / "w", [folder, *folder.parents])


class StoredChatTests(unittest.TestCase):
    def test_chats_are_encrypted_and_listed(self):
        from taset_neo.store import Store
        home = tempfile.mkdtemp()
        s = Store(home, "w")
        self.addCleanup(s.db.close)
        acp.save_chat(s, "c1", "claude", "Atlas launch secret", [{"kind": "user", "text": "Atlas launch secret"}])
        raw = s.db.execute("SELECT body FROM chats").fetchone()["body"]
        self.assertNotIn(b"Atlas", bytes(raw))
        listed = acp.chats(s)
        self.assertEqual(listed[0]["title"], "Atlas launch secret")
        acp.delete_chat(s, "c1")
        self.assertEqual(acp.chats(s), [])

    def test_verify_citations(self):
        from taset_neo import agentkit
        home = tempfile.mkdtemp()
        s = agentkit.demo_store(home)
        self.addCleanup(s.db.close)
        ref = s.search("March", agent=True)["items"][0]["citation"]
        result = acp.verify_citations(s, f"See [{ref}] and [{'f' * 32}.1.1]")
        self.assertEqual(result["verified"], [ref])
        self.assertEqual(result["unverified"], ["f" * 32 + ".1.1"])


if __name__ == "__main__":
    unittest.main()
