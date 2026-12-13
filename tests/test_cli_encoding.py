import json
import os
import subprocess
import sys
import tempfile
import unittest


class CliEncodingTests(unittest.TestCase):
    def test_retrieval_on_legacy_output_encoding(self):
        with tempfile.TemporaryDirectory() as home:
            cli = [sys.executable, "-m", "taset_neo.cli", "--home", home]
            env = dict(os.environ, PYTHONIOENCODING="cp1252")
            subprocess.run(cli + ["note", "sample", "Atlas 東京"], env=env,
                           check=True, capture_output=True)
            result = subprocess.run(cli + ["context", "Atlas"], env=env,
                                    check=True, capture_output=True)
            packet = json.loads(result.stdout.decode("cp1252"))
            self.assertIn("Atlas 東京", json.dumps(packet, ensure_ascii=False))
