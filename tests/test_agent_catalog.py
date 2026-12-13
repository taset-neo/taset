import hashlib
import io
import os
import stat
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

from taset_neo import agent_catalog as ac


def tool(folder, name):
    path = Path(folder) / name
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


MAC_ONLY = unittest.skipIf(sys.platform == "win32", "agent discovery and downloads target macOS for now")


@MAC_ONLY
class Discovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.bin, self.user, self.apps, self.home = root / "bin", root / "user", root / "Applications", root / "taset"
        for p in (self.bin, self.user, self.apps, self.home):
            p.mkdir()

    def rows(self):
        return {r["id"]: r for r in ac.discover({"PATH": str(self.bin)}, str(self.home), self.user, self.apps)}

    def test_nothing_found_on_an_empty_mac(self):
        rows = self.rows()
        self.assertFalse(any(r["found"] for r in rows.values()))
        self.assertFalse(any(r["connected"] for r in rows.values()))

    def test_found_by_command_folder_or_app_and_never_read(self):
        tool(self.bin, "hermes")
        (self.user / ".codex").mkdir()
        (self.apps / "Gemini.app").mkdir()
        rows = self.rows()
        self.assertEqual(["hermes command"], rows["hermes"]["evidence"])
        self.assertEqual(("installed", ["hermes", "acp"]), (rows["hermes"]["method"], rows["hermes"]["command"]))
        self.assertTrue(rows["hermes"]["ready"])
        self.assertEqual(["~/.codex"], rows["codex"]["evidence"])
        self.assertEqual(["Gemini app"], rows["gemini"]["evidence"])
        self.assertFalse(rows["gemini"]["ready"])  # no npx, no gemini command
        self.assertEqual(["Node.js (npx)"], rows["gemini"]["missing"])

    def test_npx_adapter_is_the_pinned_registry_package(self):
        tool(self.bin, "npx")
        (self.user / ".claude").mkdir()
        claude = self.rows()["claude"]
        self.assertEqual("npx", claude["method"])
        self.assertEqual(["npx", "-y", "@agentclientprotocol/claude-agent-acp@0.113.0"], claude["command"])
        self.assertTrue(claude["ready"])

    def test_download_needs_approval_and_a_checksum(self):
        (self.apps / "Antigravity.app").mkdir()
        row = self.rows()["antigravity"]
        self.assertEqual("download", row["method"])
        self.assertFalse(row["ready"])
        self.assertTrue(row["download"]["url"].startswith("https://dl.google.com/"))
        self.assertEqual(64, len(row["download"]["sha256"]))
        cursor = self.rows()["cursor"]  # the registry publishes no checksum for Cursor
        self.assertIsNone(cursor["download"])

    def test_connect_is_the_persons_choice(self):
        tool(self.bin, "hermes")
        ac.set_connected(self.home, "hermes")
        self.assertTrue(self.rows()["hermes"]["connected"])
        ac.set_connected(self.home, "hermes", False)
        self.assertFalse(self.rows()["hermes"]["connected"])
        self.assertIn("hermes", ac.state(self.home)["asked"])

    def test_every_known_agent_has_its_mark(self):
        for spec in ac.KNOWN:
            path = ac.logo_path(spec["id"])
            self.assertTrue(path, spec["id"])
            text = Path(path).read_text()
            self.assertIn("<svg", text)
            for bad in ("<script", "javascript:", "<foreignObject"):
                self.assertNotIn(bad, text, spec["id"])


class Response(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def zipped(files, links=()):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, (data, mode) in files.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFREG | mode) << 16
            z.writestr(info, data)
        for name in links:
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(info, "/etc/passwd")
    return buf.getvalue()


@MAC_ONLY
class Install(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def spec(self, data, url="https://example.test/agent.zip", cmd="./agent"):
        return {"url": url, "sha256": hashlib.sha256(data).hexdigest(), "cmd": cmd, "args": ["acp"], "version": "1.0"}

    def test_checked_download_unpacks_and_keeps_the_exec_bit(self):
        data = zipped({"agent": (b"#!/bin/sh\necho hi\n", 0o755)})
        cmd = ac.install(self.tmp.name, "goose", self.spec(data), opener=lambda url: Response(data))
        self.assertTrue(cmd[0].endswith("agents/goose/1.0/agent"))
        self.assertEqual("acp", cmd[1])
        self.assertTrue(os.access(cmd[0], os.X_OK))

    def test_wrong_checksum_installs_nothing(self):
        data = zipped({"agent": (b"x", 0o755)})
        spec = self.spec(data)
        spec["sha256"] = "0" * 64
        with self.assertRaises(ac.DownloadError):
            ac.install(self.tmp.name, "goose", spec, opener=lambda url: Response(data))
        self.assertFalse((Path(self.tmp.name) / "agents").exists())

    def test_refuses_paths_outside_links_http_and_missing_checksums(self):
        for data in (zipped({"../evil": (b"x", 0o644), "agent": (b"x", 0o755)}),
                     zipped({"agent": (b"x", 0o755)}, links=["link"])):
            with self.assertRaises(ac.DownloadError):
                ac.install(self.tmp.name, "goose", self.spec(data), opener=lambda url, d=data: Response(d))
        data = zipped({"agent": (b"x", 0o755)})
        with self.assertRaises(ac.DownloadError):
            ac.install(self.tmp.name, "goose", self.spec(data, url="http://example.test/a.zip"),
                       opener=lambda url: Response(data))
        spec = self.spec(data)
        spec["sha256"] = ""
        with self.assertRaises(ac.DownloadError):
            ac.install(self.tmp.name, "goose", spec, opener=lambda url: Response(data))

    def test_tar_archives(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            body = b"#!/bin/sh\n"
            info = tarfile.TarInfo("dist/agent")
            info.size, info.mode = len(body), 0o755
            t.addfile(info, io.BytesIO(body))
        data = buf.getvalue()
        cmd = ac.install(self.tmp.name, "kiro", self.spec(data, "https://example.test/a.tar.gz", "./dist/agent"),
                         opener=lambda url: Response(data))
        self.assertTrue(os.access(cmd[0], os.X_OK))
        rows = {r["id"]: r for r in ac.discover({"PATH": ""}, self.tmp.name, self.tmp.name, self.tmp.name)}
        self.assertNotEqual("downloaded", rows["kiro"]["method"])  # version folder is the snapshot's, not 1.0


if __name__ == "__main__":
    unittest.main()
