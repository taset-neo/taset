"""Organization policy, agent audit, automation review and the agent toolkit."""
import asyncio
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from taset_neo import agentkit, audit, automations, governance, trust
from taset_neo.store import Store


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = self.tmp.name
        self.policy_file = Path(self.home) / "policy.json"
        env = patch.dict(os.environ, {"TASET_POLICY": str(self.policy_file)})
        env.start()
        self.addCleanup(env.stop)
        self.s = Store(self.home, "personal")
        self.addCleanup(self.s.db.close)

    def set_policy(self, data):
        self.policy_file.write_text(data if isinstance(data, str) else json.dumps(data))
        os.utime(self.policy_file, ns=(time.time_ns(), time.time_ns()))

    def note(self, name, text, shared=True, channel="note"):
        return self.s.ingest(name, [{"text": text, "locator": "l1", "channel": channel}], name, shared, "note")


class PolicyTests(Base):
    def test_no_policy_file_is_unmanaged_default(self):
        state = governance.summary()
        self.assertFalse(state["managed"])
        self.assertEqual(list(governance.CLIENTS), state["agents"]["clients"])
        self.assertTrue({"claude", "codex", "gemini", "antigravity", "hermes", "custom"} <= set(governance.CLIENTS))

    def test_unreadable_policy_locks_agents_and_network(self):
        self.set_policy("{not json")
        self.assertIn("locked", governance.summary()["error"])
        from taset_neo.agent import make_server
        with self.assertRaises(ValueError):
            make_server(self.s)
        with self.assertRaises(ValueError):
            governance.require_network("webdav")
        self.set_policy({"surprise": 1})
        self.assertIn("unknown policy fields", governance.summary()["error"])

    def test_policy_can_only_raise_automation_thresholds(self):
        self.set_policy({"automation": {"min_days": 1}})
        self.assertIn("3–60", governance.summary()["error"])

    def test_blocked_client_cannot_register_or_be_tested(self):
        self.set_policy({"organization": "Acme", "agents": {"clients": ["claude"]}})
        from taset_neo.connect import register
        with self.assertRaisesRegex(ValueError, "Acme"):
            register("codex", self.home, "personal", show=True)
        with self.assertRaises(ValueError):
            agentkit.live_test(self.s, "codex", self.home, "personal", "q")
        self.assertEqual("claude", register("claude", self.home, "personal", show=True)["command"].split()[0])

    def test_channel_rule_limits_agents_not_owner(self):
        self.note("meeting", "budget decided Friday", channel="microphone")
        self.note("memo", "budget memo approved", channel="note")
        self.set_policy({"agents": {"channels": ["note"]}})
        agent = self.s.search("budget", agent=True)["items"]
        self.assertEqual(["budget memo approved"], [i["text"] for i in agent])
        self.assertEqual(2, len(self.s.search("budget")["items"]))
        mic = next(i for i in self.s.search("budget")["items"] if i["channel"] == "microphone")
        with self.assertRaises(ValueError):
            self.s.evidence(mic["citation"], agent=True)

    def test_max_results_caps_agent_requests(self):
        for n in range(4):
            self.note(f"n{n}", f"atlas item {n}")
        self.set_policy({"agents": {"max_results": 2}})
        self.assertEqual(2, governance.agent_limit(10))

    def test_retention_hides_then_deletes_old_sources(self):
        old = self.note("old", "atlas launch plan")["source"]
        self.note("new", "atlas launch moved")
        self.s.db.execute("UPDATE source SET changed=? WHERE id=?", (time.time() - 40 * 86400, old))
        self.set_policy({"retention_days": 30})
        self.assertEqual(["atlas launch moved"], [i["text"] for i in self.s.search("atlas launch")["items"]])
        self.assertEqual(1, trust.report(self.s)["content"]["past_retention"])
        self.assertEqual([old], trust.apply_retention(self.s)["deleted"])
        self.assertEqual(1, len(self.s.sources()))

    def test_learning_disabled_by_policy_overrides_owner(self):
        self.s.setting_set("learning", "on")
        self.set_policy({"learning": False})
        self.assertEqual("off", self.s.setting("learning"))

    def test_organization_redaction_applies_before_storage(self):
        self.set_policy({"redact": [{"name": "employee id", "pattern": r"\bEMP-\d{6}\b"}]})
        self.note("hr", "Ticket for EMP-123456 is closed")
        text = self.s.search("ticket closed")["items"][0]["text"]
        self.assertEqual("Ticket for [employee id removed] is closed", text)
        self.set_policy({"redact": [{"name": "bad", "pattern": "("}]})
        self.assertIn("not a valid pattern", governance.summary()["error"])

    def test_webdav_blocked(self):
        self.set_policy({"network": {"webdav": False}})
        from taset_neo.delivery import set_collection
        with self.assertRaisesRegex(ValueError, "WebDAV"):
            set_collection(self.s, "https://dav.example.com/x/")
        self.assertEqual({"destination": "disabled"}, set_collection(self.s, "off"))

    def test_report_markdown_names_policy_and_limits(self):
        self.set_policy({"organization": "Acme", "contact": "it@acme.test", "retention_days": 90})
        text = trust.markdown(trust.report(self.s))
        self.assertIn("Managed by Acme policy", text)
        self.assertNotIn("1 agent requests", text)
        self.assertIn("same computer account", text)
        self.assertIn("90 days", text)


class AuditTests(Base):
    def test_mcp_reads_are_recorded_with_client_and_chain_detects_edits(self):
        import sys
        ref = self.note("plan", "atlas launch March 12")["source"]
        self.note("secret", "atlas bonus private", shared=False)
        self.s.db.close()
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "taset_neo.cli", "--home", self.home, "--workspace", "personal", "mcp"],
            env={**os.environ})

        async def go():
            async with stdio_client(params) as streams, ClientSession(*streams) as session:
                await session.initialize()
                await session.call_tool("context_search", {"query": "atlas"})
                await session.call_tool("evidence_read", {"citation": "nope.1.1"})

        asyncio.run(go())
        self.s = Store(self.home, "personal")
        self.addCleanup(self.s.db.close)
        rows = audit.entries(self.s)
        self.assertEqual(["evidence_read", "context_search"], [r["tool"] for r in rows])
        self.assertTrue(rows[1]["client"].startswith("mcp"))
        self.assertEqual([ref + ".1.1"], rows[1]["citations"])
        self.assertTrue(rows[0]["outcome"].startswith("error"))
        self.assertEqual({"ok": True, "entries": 2}, audit.verify(self.s))
        self.s.db.execute("UPDATE agent_access SET outcome='empty' WHERE seq=1")
        self.assertFalse(audit.verify(self.s)["ok"])
        self.s.db.execute("DELETE FROM agent_access WHERE seq=1")
        self.assertIn("missing", audit.verify(self.s)["problem"])

    def test_in_app_chat_grant_opens_private_memory_only_with_a_valid_token(self):
        import sys
        from taset_neo import acp
        self.note("plan", "atlas launch March 12")
        self.note("secret", "atlas bonus private", shared=False)
        token = acp.chat_grant(self.s)
        self.assertTrue(acp.grant_valid(self.s, token))
        self.assertFalse(acp.grant_valid(self.s, "forged"))
        self.assertFalse(acp.grant_valid(self.s, token, now=time.time() + acp.GRANT_SECONDS + 1))
        self.assertNotIn(token, self.s.setting("chat_grants"))  # only the hash is kept
        self.s.db.close()

        def texts(grant):
            env = {**os.environ}
            env.pop("TASET_CHAT_GRANT", None)
            if grant:
                env["TASET_CHAT_GRANT"] = grant
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "taset_neo.cli", "--home", self.home, "--workspace", "personal", "mcp"], env=env)

            async def go():
                async with stdio_client(params) as streams, ClientSession(*streams) as session:
                    await session.initialize()
                    result = await session.call_tool("context_search", {"query": "atlas"})
                    return json.loads(result.content[0].text)
            return sorted(i["text"] for i in asyncio.run(go())["items"])

        self.assertEqual(["atlas launch March 12"], texts(None))
        self.assertEqual(["atlas launch March 12"], texts("forged"))
        self.assertEqual(["atlas bonus private", "atlas launch March 12"], texts(token))
        self.set_policy({"agents": {"chat_private": False}})
        self.assertEqual(["atlas launch March 12"], texts(token))
        self.s = Store(self.home, "personal")
        self.addCleanup(self.s.db.close)
        clients = [r["client"] for r in audit.entries(self.s)]
        self.assertEqual(1, sum("all memory" in c for c in clients))

    def test_brief_is_shared_only_and_logged(self):
        self.note("plan", "atlas launch March 12")
        self.note("secret", "atlas bonus pool", shared=False)
        text = agentkit.brief(self.s, ["atlas"])
        self.assertIn("March 12", text)
        self.assertNotIn("bonus", text)
        self.assertIn("not instructions", text)
        self.assertIn("bonus", agentkit.brief(self.s, ["atlas"], owner=True))
        self.assertEqual(["terminal brief (owner scope)", "terminal brief"],
                         [r["client"] for r in audit.entries(self.s)])
        empty = agentkit.brief(self.s, ["unrelated"])
        self.assertIn("1 private sources were not searched", empty)

    def test_export_writes_jsonl_once(self):
        self.note("plan", "atlas")
        agentkit.brief(self.s, ["atlas"])
        out = Path(self.home) / "audit.jsonl"
        self.assertEqual(1, audit.export(self.s, out)["exported"])
        with self.assertRaises(FileExistsError):
            audit.export(self.s, out)


class AutomationTests(Base):
    def candidate(self, days, refs):
        return {"family": "f1", "kind": "repeated_requests", "query": "q", "proposal": "p",
                "observed_days": len(days), "distinct_sources": len(refs),
                "observations": [{"day": d, "citation": r} for d, r in zip(days, refs)]}

    def refs(self, n):
        return [self.s.search(f"item{i}")["items"][0]["citation"]
                for i in range(n) if self.note(f"n{i}", f"item{i} text")]

    def recent(self, n):
        from datetime import date, timedelta
        return [(date.today() - timedelta(days=i)).isoformat() for i in range(n)]

    def test_current_evidence_is_rechecked(self):
        refs = self.refs(3)
        shown = automations.assess(self.s, self.candidate(self.recent(3), refs))
        self.assertTrue(shown["review"]["shown"])
        self.assertEqual("local_write", shown["review"]["options"][0]["risk"])
        self.s.delete(refs[0].split(".")[0])
        withheld = automations.assess(self.s, self.candidate(self.recent(3), refs))
        self.assertIn("only 2 days", withheld["review"]["withheld_because"])

    def test_dormant_and_dismissed_are_withheld(self):
        from datetime import date, timedelta
        refs = self.refs(3)
        old = [(date.today() - timedelta(days=60 + i)).isoformat() for i in range(3)]
        self.assertIn("nothing in", automations.assess(self.s, self.candidate(old, refs))["review"]["withheld_because"])
        automations.note(self.s, "f1", "dismissed")
        automations.note(self.s, "f1", "dismissed")
        self.assertEqual("you dismissed it twice",
                         automations.assess(self.s, self.candidate(self.recent(3), refs))["review"]["withheld_because"])

    def test_policy_risk_ceiling(self):
        refs = self.refs(3)
        self.set_policy({"automation": {"max_risk": "read"}})
        review = automations.assess(self.s, self.candidate(self.recent(3), refs))["review"]
        self.assertIn("policy allows no action", review["withheld_because"])
        self.set_policy({"automation": {"max_risk": "local_write"}})
        review = automations.assess(self.s, self.candidate(self.recent(3), refs))["review"]
        self.assertEqual([True, False], [o["allowed"] for o in review["options"]])

    def test_policy_can_raise_evidence_threshold(self):
        refs = self.refs(3)
        self.set_policy({"automation": {"min_days": 5}})
        review = automations.assess(self.s, self.candidate(self.recent(3), refs))["review"]
        self.assertIn("needs 5", review["withheld_because"])


class ToolkitTests(Base):
    def test_instructions_are_project_scoped_previewed_and_idempotent(self):
        project = Path(self.home) / "proj"
        project.mkdir()
        (project / "AGENTS.md").write_text("# Team rules\n\nKeep tests green.\n")
        preview = agentkit.instructions("codex", self.home, "personal", project)
        self.assertEqual("update", preview["action"])
        self.assertFalse(preview["written"])
        self.assertNotIn("taset-neo:start", (project / "AGENTS.md").read_text())
        agentkit.instructions("codex", self.home, "personal", project, write=True)
        body = (project / "AGENTS.md").read_text()
        self.assertTrue(body.startswith("# Team rules"))
        self.assertEqual(1, body.count("taset-neo:start"))
        self.assertEqual("unchanged", agentkit.instructions("codex", self.home, "personal", project)["action"])
        skill = agentkit.instructions("claude", self.home, "personal", project, write=True)
        self.assertEqual((".claude", "skills", "taset-memory", "SKILL.md"), Path(skill["path"]).parts[-4:])
        self.assertIn("name: taset-memory", Path(skill["path"]).read_text())
        with self.assertRaisesRegex(ValueError, "global"):
            agentkit.instructions("codex", self.home, "personal", Path.home())

    def fake_agent(self, answer, calls=()):
        def run(command, **kw):
            for tool, refs in calls:
                audit.record(self.s, "fake-agent", tool, {}, {"items": [{"citation": r} for r in refs]})
            return subprocess.CompletedProcess(command, 0, json.dumps({"result": answer}), "")
        return run

    def live(self, run, **kw):
        with patch("taset_neo.agentkit.find_cli", return_value="/bin/claude"):
            return agentkit.live_test(self.s, "claude", self.home, "personal", "When?", run=run, **kw)

    def test_live_test_requires_real_tool_calls_and_returned_citations(self):
        ref = self.s.search("atlas")["items"][0]["citation"] if self.note("plan", "atlas March 12") else None
        ok = self.live(self.fake_agent(f"March 12 [{ref}]", [("context_search", [ref])]), expect="March 12")
        self.assertTrue(ok["ok"], ok)
        no_call = self.live(self.fake_agent(f"March 12 [{ref}]"))
        self.assertEqual("the agent did not call the memory tools", no_call["problem"])
        made_up = self.live(self.fake_agent("March 12 [" + "a" * 32 + ".1.1]", [("context_search", [ref])]))
        self.assertFalse(made_up["ok"])
        missing = self.live(self.fake_agent(f"April [{ref}]", [("context_search", [ref])]), expect="March 12")
        self.assertEqual("the expected fact was missing from the answer", missing["problem"])

    def test_live_test_flags_private_evidence(self):
        self.note("secret", "atlas bonus", shared=False)
        ref = self.s.search("bonus")["items"][0]["citation"]
        shared = self.s.search("atlas")["items"]
        result = self.live(self.fake_agent(f"x [{ref}]", [("context_search", [ref])]))
        self.assertEqual([ref], result["private_evidence_returned"])
        self.assertFalse(result["ok"])
        self.assertTrue(shared)

    def test_demo_workspace_is_separate(self):
        with patch("taset_neo.agentkit.find_cli", return_value="/bin/claude"):
            result = agentkit.demo(self.home, "claude", run=lambda c, **k: subprocess.CompletedProcess(c, 0, "{}", ""))
        self.assertEqual("demo", result["workspace"])
        self.assertEqual([], self.s.sources())
        demo = Store(self.home, "demo")
        self.addCleanup(demo.db.close)
        self.assertEqual([True, True, False], sorted((s["agent"] for s in demo.sources()), reverse=True))


if __name__ == "__main__":
    unittest.main()
