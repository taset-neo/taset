import tempfile
import unittest
import zipfile
from pathlib import Path

from taset_neo.inputs import read_input
from taset_neo.store import Store


class Documents(unittest.TestCase):
    def test_office_mail_table_and_multiline_secret(self):
        with tempfile.TemporaryDirectory() as root:
            s = Store(root, "desk")
            try:
                path = Path(root) / "issues.csv"
                path.write_text(
                    'Ticket,Title,API Key\nA17,"Atlas, closes Tuesday",canarycredential\n'
                )
                source, kind, spans = read_input(path)
                self.assertEqual(spans[0]["locator"], "row 2")
                s.ingest(path.name, spans, source, True, kind)
                self.assertFalse(s.search("canarycredential", agent=True)["items"])
                path = Path(root) / "note.docx"
                with zipfile.ZipFile(path, "w") as z:
                    z.writestr(
                        "word/document.xml",
                        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:r><w:t>synthetic title</w:t></w:r></w:p></w:document>',
                    )
                self.assertEqual(read_input(path)[2][0]["text"], "synthetic title")
                path = Path(root) / "thread.eml"
                path.write_text(
                    "Subject: Launch\nDate: Tue, 16 Jun 2026 11:00:00 +0000\n\nAtlas Tuesday\n"
                )
                self.assertEqual(
                    read_input(path)[2][-1]["recorded_at"], "2026-06-16T11:00:00+00:00"
                )
                secret = [
                    {"text": line, "locator": "note"}
                    for line in [
                        "-----BEGIN PRIVATE KEY-----",
                        "privatecanary",
                        "-----END PRIVATE KEY-----",
                        "ordinary evidence",
                    ]
                ]
                s.ingest("demo", secret, "key", True)
                self.assertFalse(s.search("privatecanary", agent=True)["items"])
                self.assertTrue(s.search("ordinary", agent=True)["items"])
            finally:
                s.db.close()
