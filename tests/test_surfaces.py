"""CLI and agent surfaces for the timeline, health, recap and channel-scoped search."""
import asyncio
import json
import subprocess
import sysconfig
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from taset_neo import meeting
from taset_neo.store import Store
from test_timeline import make_meeting


def decode(path):
    text = {"system": "We decided to ship the budget on Friday",
            "microphone": "I will send the budget notes"}[path.stem]
    return {"spans": [{"text": text, "start_ms": 250}]}


class Surfaces(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = self.temp.name
        self.bin = str(Path(sysconfig.get_path("scripts")) / "taset")
        self.start = (datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)).isoformat()
        self.day = self.start[:10]
        store = Store(self.home, "personal")
        make_meeting(Path(self.home) / "m", "m1", self.start)
        meeting.index(store, Path(self.home) / "m", decode)
        store.ingest("note", [{"text": "budget memo is private", "locator": "n"}], "n", False, "note")
        store.db.close()

    def cli(self, *args):
        call = subprocess.run([self.bin, "--home", self.home, *args], capture_output=True, text=True)
        self.assertEqual(0, call.returncode, call.stderr)
        return json.loads(call.stdout)

    def test_channel_filter_narrows_and_never_hides_other_scopes(self):
        everything = self.cli("context", "budget")["items"]
        self.assertEqual({"screen", "system", "microphone", "note"}, {(i.get("channel") or i["kind"]) for i in everything})
        only = self.cli("context", "budget", "--channel", "microphone")["items"]
        self.assertEqual(["I will send the budget notes"], [i["text"] for i in only])
        notes = self.cli("context", "budget", "--channel", "note")["items"]
        self.assertEqual(["budget memo is private"], [i["text"] for i in notes])
        packet = self.cli("packet", "budget", "--channel", "system")
        self.assertEqual(1, len(packet["items"]))
        self.assertEqual("insufficient", self.cli("context", "budget", "--channel", "nothing")["status"])

    def test_cli_timeline_around_health_recap(self):
        view = self.cli("timeline", self.day)
        self.assertEqual(["screen", "system", "microphone"], [e["channel"] for e in view["events"]])
        self.assertEqual([self.day], [d["day"] for d in self.cli("timeline", "--days")][:1])
        mic = self.cli("timeline", self.day, "--channel", "microphone")["events"]
        self.assertEqual(1, len(mic))
        near = self.cli("around", mic[0]["citation"], "--seconds", "5")
        self.assertEqual(3, len(near["events"]))
        report = self.cli("health", self.day)
        self.assertEqual(1, report["summary"]["total"])
        self.assertEqual("complete", report["captures"][0]["state"])
        recap = self.cli("recap", self.day)
        self.assertEqual("ok", recap["status"])
        empty = self.cli("recap", (datetime.fromisoformat(self.start) - timedelta(days=30)).date().isoformat())
        self.assertEqual("empty", empty["status"])

    def test_cli_prepare_stages_a_draft_without_writing(self):
        run = self.cli("recap", self.day, "--prepare")
        self.assertEqual("ready", run["state"])
        self.assertFalse(Path(run["target"]).exists())

    def test_mcp_tools_respect_sharing(self):
        store = Store(self.home, "personal")
        sid = next(s["id"] for s in store.sources() if s["name"].endswith("system"))
        store.revise(sid, 1, agent=True)
        store.db.close()

        async def run():
            params = StdioServerParameters(command=self.bin, args=["--home", self.home, "mcp"])
            async with stdio_client(params) as streams, ClientSession(*streams) as client:
                await client.initialize()
                day = (await client.call_tool("timeline_day", {"day": self.day})).structuredContent
                self.assertEqual(["system"], [e["channel"] for e in day["events"]])
                around = await client.call_tool("evidence_around", {"citation": day["events"][0]["citation"]})
                self.assertFalse(around.isError, around.content)
                self.assertEqual(1, len(around.structuredContent["events"]))
                recap = (await client.call_tool("recap_day", {"day": self.day})).structuredContent
                self.assertEqual(["decisions"], [s["key"] for s in recap["sections"]])
                found = (await client.call_tool("context_search", {"query": "budget", "channel": "microphone"})).structuredContent
                self.assertEqual([], found["items"])

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
