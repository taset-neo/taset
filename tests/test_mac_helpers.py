import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from taset_neo import mac_helpers


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.source = Path(self.tmp.name) / "window.swift"
        self.source.write_text("print(1)")
        patch = mock.patch.dict(os.environ, {"TASET_HELPER_CACHE": str(Path(self.tmp.name) / "cache")})
        patch.start()
        self.addCleanup(patch.stop)

    def builder(self, code=0):
        calls = []

        def run(words, **_):
            calls.append(words)
            if not code:
                Path(words[-1]).write_text("binary")
                Path(words[-1]).chmod(0o755)
            return mock.Mock(returncode=code)
        return calls, run

    def test_the_reader_is_compiled_once_and_again_only_when_its_source_changes(self):
        calls, run = self.builder()
        first = mac_helpers.compiled("window", self.source, run=run)
        self.assertEqual(first, mac_helpers.compiled("window", self.source, run=run))
        self.assertEqual(1, len(calls))
        self.source.write_text("print(2)")
        second = mac_helpers.compiled("window", self.source, run=run)
        self.assertNotEqual(first, second)
        self.assertEqual([second.name], [p.name for p in mac_helpers.cache_dir().iterdir()])

    def test_a_failed_build_leaves_nothing_behind_and_falls_back(self):
        calls, run = self.builder(code=1)
        self.assertIsNone(mac_helpers.compiled("window", self.source, run=run))
        self.assertEqual([], list(mac_helpers.cache_dir().iterdir()))

    def test_a_reader_that_cannot_be_built_is_reported_with_what_the_compiler_said(self):
        calls, run = self.builder(code=1)

        def failing(words, **kw):
            run(words, **kw)
            return mock.Mock(returncode=1, stderr="error: you have not agreed to the Xcode license agreements")
        self.assertIsNone(mac_helpers.compiled("window", self.source, run=failing))
        with mock.patch.object(mac_helpers.sys, "platform", "darwin"), \
                mock.patch.object(mac_helpers, "command", lambda name: ["/usr/bin/swift", str(self.source)]):
            result = mac_helpers.prepare("window")
        self.assertFalse(result["ready"])  # not "ready" with a slow fallback that fails silently at every reading
        self.assertIn("Xcode license", result["error"])
        self.assertIn("xcode-select --install", result["error"])

    def test_without_apples_tools_it_says_how_to_get_them_instead_of_popping_a_window(self):
        with mock.patch.object(mac_helpers, "_TOOLS", False), \
                mock.patch.object(mac_helpers.Path, "is_file", lambda self: self.suffix == ".swift"):
            with self.assertRaises(ValueError) as caught:
                mac_helpers.command("window")
        self.assertIn("xcode-select --install", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
