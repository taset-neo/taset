import json
import tempfile
import unittest
from pathlib import Path

from taset_neo import acp, audit, signals, simulate
from taset_neo.store import Store

CANARIES = ["Contoso", "Northwind", "Invoice", "login loop", "docs.example.com", "Priya", "SSO", "runbook",
            "Ticket", "CRM", "ERP", "secret-chat-question"]


class SignalsTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.s = Store(self.home, "sim")
        self.addCleanup(self.s.db.close)
        simulate.run(self.s, "support", days=6)
        from taset_neo.web import action
        ref = self.s.search("login loop")["items"][0]["citation"]
        src = next(x for x in self.s.sources() if x["id"] == ref.split(".")[0])
        action(self.s, {"op": "grant", "source": src["id"], "revision": src["revision"], "audience": "agent"})
        ref = self.s.search("login loop", agent=True)["items"][0]["citation"]
        acp.save_chat(self.s, "c1", "claude", "secret-chat-question about Contoso", [
            {"kind": "user", "text": "secret-chat-question about Contoso"},
            {"kind": "tool", "id": "t", "title": "mcp__taset__context_search", "status": "completed"},
            {"kind": "tool", "id": "u", "title": "Bash: cat /etc/hosts", "status": "failed"},
            {"kind": "permission", "id": "u", "title": "Bash", "choice": "Reject"},
            {"kind": "text", "text": f"Contoso reported it [{ref}]"}])
        audit.record(self.s, "claude-code 2.1.330", "context_search", {"query": "Contoso SSO"}, {"x": ref})

    def test_counts_without_content(self):
        body = signals.build(self.s, days=7)
        dumped = json.dumps(body)
        for canary in CANARIES:
            self.assertNotIn(canary.casefold(), dumped.casefold(), canary)
        self.assertNotRegex(dumped, r"[0-9a-f]{32}\.\d+\.\d+")
        self.assertGreater(sum(d["readings"] for d in body["days"].values()), 10)
        apps = set().union(*(d["apps"] for d in body["days"].values()))
        self.assertTrue(apps <= {"Chrome", "Slack", "Zendesk", "Mail", "Safari", "Notes", "other app"}, apps)
        chat = body["chats"][0]
        self.assertEqual((chat["turns"], chat["tool_calls_memory"], chat["tool_calls_other"]), (1, 1, 1))
        self.assertEqual(chat["permissions"]["rejected"], 1)
        self.assertEqual(chat["citations_verified"], 1)
        self.assertEqual(body["agent_reads"][0]["client"], "claude")
        self.assertTrue(body["recommendations"])

    def test_export_needs_the_previewed_digest(self):
        shown = signals.preview(self.s, 7)
        out = Path(tempfile.mkdtemp()) / "signals.json"
        with self.assertRaises(ValueError):
            signals.export(self.s, 7, "0" * 64, out)
        result = signals.export(self.s, 7, shown["digest"], out)
        self.assertEqual(json.loads(out.read_text())["digest"], shown["digest"])
        with self.assertRaises(FileExistsError):
            signals.export(self.s, 7, shown["digest"], out)
        self.assertGreater(result["bytes"], 100)


if __name__ == "__main__":
    unittest.main()


class VersionTests(unittest.TestCase):
    def test_package_version_matches_pyproject(self):
        import re
        import taset_neo
        text = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text()
        self.assertEqual(re.search(r'^version = "([^"]+)"', text, re.M).group(1), taset_neo.__version__)
