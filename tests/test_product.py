import asyncio
import json
import subprocess
import sys
import sysconfig
import tempfile
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class Product(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = self.temp.name
        self.bin = str(
            Path(sysconfig.get_path("scripts"))
            / ("taset.exe" if sys.platform == "win32" else "taset")
        )

    def cli(self, *args, ok=True):
        call = subprocess.run(
            [self.bin, "--home", self.home, *args],
            check=False,
            capture_output=True,
            text=True,
        )
        if not ok:
            self.assertNotEqual(call.returncode, 0)
            return call.stderr
        self.assertEqual(call.returncode, 0, call.stderr)
        return json.loads(call.stdout)

    def test_import_revision_delete(self):
        path = Path(self.home) / "atlas.txt"
        path.write_text("Atlas closes Tuesday")
        first = self.cli("import", str(path))
        self.assertTrue(self.cli("import", str(path))["unchanged"])
        ref = self.cli("context", "Atlas")["items"][0]["citation"]
        self.assertEqual(self.cli("evidence", ref)["text"], "Atlas closes Tuesday")
        self.assertEqual(
            self.cli("--workspace", "elsewhere", "context", "Atlas")["items"], []
        )
        path.write_text("Atlas closes Friday")
        self.assertEqual(self.cli("import", str(path))["revision"], 2)
        self.cli("evidence", ref, ok=False)
        self.assertFalse(self.cli("context", "Tuesday")["items"])
        self.cli("delete", first["source"])
        self.cli("import", str(path), ok=False)
        self.assertFalse(self.cli("context", "Atlas")["items"])

    def test_mcp_real_transport(self):
        self.cli("note", "public", "Atlas shared Tuesday", "--share-with-agent")
        self.cli("note", "private", "Atlas unpublished Wednesday")
        self.cli("note", "trip", "Lisbon google.com/search?q=cheap+flights&sid=42", "--share-with-agent")

        async def run():
            proc = StdioServerParameters(
                command=self.bin, args=["--home", self.home, "mcp"]
            )
            async with stdio_client(proc) as streams, ClientSession(*streams) as client:
                await client.initialize()
                res = await client.call_tool("context_search", {"query": "Atlas"})
                self.assertFalse(res.isError, res.content)
                items = res.structuredContent["items"]
                self.assertEqual([x["text"] for x in items], ["Atlas shared Tuesday"])
                detail = await client.call_tool(
                    "evidence_read", {"citation": items[0]["citation"]}
                )
                self.assertEqual(detail.structuredContent["text"], items[0]["text"])
                res = await client.call_tool("context_search", {"query": "Lisbon"})
                text = res.structuredContent["items"][0]["text"]
                self.assertIn("google.com/search?…", text)  # the page, not the search words
                self.assertNotIn("cheap+flights", text)

        asyncio.run(run())
