import plistlib
import sys
import tempfile
import unittest
from pathlib import Path

from taset_neo import login_item


class LoginItemTests(unittest.TestCase):
    def test_writes_and_removes_a_background_login_agent(self):
        with tempfile.TemporaryDirectory() as home:
            app = Path("/Applications/Taset Neo.app")
            self.assertFalse(login_item.enabled(home))
            login_item.set_enabled(True, app, home)
            self.assertTrue(login_item.enabled(home))
            plist = plistlib.loads(login_item.path(home).read_bytes())
            self.assertEqual(["/usr/bin/open", "-g", "-a", str(app), "--args", "--background"], plist["ProgramArguments"])
            self.assertTrue(plist["RunAtLoad"])
            login_item.set_enabled(False, app, home)
            self.assertFalse(login_item.enabled(home))
            with self.assertRaises(ValueError):
                login_item.set_enabled(True, None, home)

    def test_only_the_installed_mac_app(self):
        self.assertFalse(login_item.available(None))
        self.assertEqual(sys.platform == "darwin", login_item.available(Path("/Applications/Taset Neo.app")))


if __name__ == "__main__":
    unittest.main()
