import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from taset_neo.filesystem import private_directory
from taset_neo.keys import protect
from taset_neo.store import Store


class WorkspaceKeyTests(unittest.TestCase):
    def test_wrapped_reopen_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            key_dir = Path(tmp) / "secrets"
            private_directory(key_dir)
            master = key_dir / "wrapping"
            master.write_bytes(os.urandom(32))
            master.chmod(0o600)
            s = Store(tmp, "unit")
            s.ingest(
                "sample",
                [{"text": "Synthetic canary", "locator": "fixture"}],
                "fixture",
            )
            key = s.key
            with patch.dict(os.environ, {"TASET_WRAPPING_KEY_FILE": str(master)}):
                protect(s, "file")
                self.assertNotIn(key, (s.directory / "workspace.key").read_bytes())
                s.db.close()
                reopened = Store(tmp, "unit")
                self.assertEqual(reopened.search("canary")["status"], "matches")
                self.assertEqual(reopened.key_storage, "file")
                reopened.db.close()
                master.write_bytes(os.urandom(32))
                with self.assertRaisesRegex(ValueError, "cannot unlock"):
                    Store(tmp, "unit")
            with self.assertRaisesRegex(ValueError, "requires"):
                Store(tmp, "unit")
