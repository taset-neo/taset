import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from taset_neo import filesystem, watch
from taset_neo.store import Store


@unittest.skipUnless(os.name == "nt", "Windows ACL and reparse-point integration")
class WindowsService(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def junction(self, link, target):
        subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            check=True,
        )

    def test_private_acl_and_broad_grant_refused(self):
        from taset_neo.winfs import private_acl

        s = Store(self.root, "desk")
        self.assertEqual(s.key_storage, "dpapi")
        self.assertNotIn(s.key, (s.directory / "workspace.key").read_bytes())
        s.db.close()
        self.assertTrue(private_acl(s.directory))
        self.assertTrue(private_acl(s.directory / "workspace.key"))
        subprocess.run(
            ["icacls", str(s.directory), "/grant", "*S-1-1-0:(RX)"],
            check=True,
            capture_output=True,
        )
        self.assertFalse(private_acl(s.directory))
        with self.assertRaisesRegex(ValueError, "private"):
            Store(self.root, "desk")

    def test_junctions_are_refused_for_workspace_and_watch(self):
        outside = self.root / "outside"
        outside.mkdir()
        alias = self.root / "alias"
        self.junction(alias, outside)
        with self.assertRaisesRegex(ValueError, "reparse"):
            Store(alias, "desk")
        s = Store(self.root, "desk")
        self.addCleanup(s.db.close)
        watch.init(s)
        with self.assertRaisesRegex(ValueError, "reparse"):
            watch.add(s, alias)
        selected = self.root / "project"
        selected.mkdir()
        watch.add(s, selected)
        selected.rmdir()
        self.junction(selected, outside)
        (outside / "notes.jsonl").write_text(
            json.dumps(
                {
                    "type": "user",
                    "message": {"role": "user", "content": "outsidecanary"},
                }
            )
            + "\n"
        )
        self.assertEqual(watch.sync(s).get("unavailable_folders"), 1)
        self.assertFalse(s.search("outsidecanary")["items"])

    def test_closed_temp_publish_is_exclusive(self):
        folder = self.root / "locked"
        filesystem.private_directory(folder)
        target = folder / "key"
        with filesystem.staged_path(folder) as src:
            src.write_bytes(b"first")
            filesystem.publish(src, target)
        with filesystem.staged_path(folder) as src:
            src.write_bytes(b"second")
            with self.assertRaises(FileExistsError):
                filesystem.publish(src, target)
            filesystem.publish(src, target, replace=True)
        self.assertEqual(target.read_bytes(), b"second")
