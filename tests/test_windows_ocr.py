import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from taset_neo import inputs

SCRIPT = Path(inputs.__file__).with_name("windows_ocr.ps1")
POWERSHELL = (
    Path(os.environ.get("SystemRoot") or r"C:\Windows")
    / "System32/WindowsPowerShell/v1.0/powershell.exe"
)

RENDER = r"""
param([string]$Out)
Add-Type -AssemblyName System.Drawing
$bmp = New-Object System.Drawing.Bitmap 900, 220
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.Clear([System.Drawing.Color]::White)
$g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit
$font = New-Object System.Drawing.Font 'Arial', 40, ([System.Drawing.FontStyle]::Bold), ([System.Drawing.GraphicsUnit]::Pixel)
$g.DrawString('INVOICE 4821 APPROVED', $font, [System.Drawing.Brushes]::Black, 20, 30)
$g.DrawString('Refund pending review', $font, [System.Drawing.Brushes]::Black, 20, 120)
$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
"""


def completed(stdout=b"", stderr=b"", code=0):
    return subprocess.CompletedProcess([], code, stdout, stderr)


class Dispatch(unittest.TestCase):
    """Cross-platform: the platform branch and helper contract, no Windows needed."""

    def write(self, root, name):
        path = Path(root) / name
        path.write_bytes(b"x")
        return path

    def test_windows_audio_and_video_are_reported_unsupported(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(
            inputs.sys, "platform", "win32"
        ), mock.patch.object(inputs.subprocess, "run") as run:
            for name in ("a.wav", "a.mp3", "a.m4a", "a.mp4", "a.mov", "a.aiff"):
                with self.assertRaisesRegex(ValueError, "audio and video.*Windows"):
                    inputs.read_input(self.write(root, name))
            with self.assertRaisesRegex(ValueError, "HEIC"):
                inputs.read_input(self.write(root, "a.heic"))
            run.assert_not_called()

    def test_windows_image_runs_bounded_inbox_powershell(self):
        payload = {
            "kind": "image",
            "spans": [{"text": "hello", "bounds": [0.1, 0.2, 0.3, 0.1]}, {"text": ""}],
        }
        with tempfile.TemporaryDirectory() as root, mock.patch.object(
            inputs.sys, "platform", "win32"
        ), mock.patch.object(
            inputs.Path, "exists", return_value=True
        ), mock.patch.object(
            inputs.subprocess, "run", return_value=completed(json.dumps(payload).encode())
        ) as run:
            source, kind, spans = inputs.read_input(self.write(root, "shot.png"))
        args, kwargs = run.call_args
        self.assertTrue(args[0][0].lower().endswith("powershell.exe"))
        self.assertIn("-NonInteractive", args[0])
        self.assertEqual(kwargs["timeout"], inputs.WINDOWS_OCR_TIMEOUT)
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kind, "image")
        self.assertEqual([s["text"] for s in spans], ["hello"])
        self.assertEqual(spans[0]["bounds"], [0.1, 0.2, 0.3, 0.1])

    def test_windows_failures_are_explicit(self):
        cases = [
            (completed(stderr=b"no OCR language pack", code=2), "language pack"),
            (completed(b"not json"), "unreadable"),
            (completed(b'{"kind":"audio","spans":[]}'), "unreadable"),
            (completed(b" " * (inputs.WINDOWS_OCR_MAX_OUTPUT + 1)), "too large"),
        ]
        for result, message in cases:
            with self.subTest(message=message), tempfile.TemporaryDirectory() as root:
                with mock.patch.object(inputs.sys, "platform", "win32"), mock.patch.object(
                    inputs.Path, "exists", return_value=True
                ), mock.patch.object(inputs.subprocess, "run", return_value=result):
                    with self.assertRaisesRegex(ValueError, message):
                        inputs.read_input(self.write(root, "shot.jpg"))
        with tempfile.TemporaryDirectory() as root, mock.patch.object(
            inputs.sys, "platform", "win32"
        ), mock.patch.object(inputs.Path, "exists", return_value=True), mock.patch.object(
            inputs.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired("powershell", 1),
        ):
            with self.assertRaisesRegex(ValueError, "timed out"):
                inputs.read_input(self.write(root, "shot.png"))

    def test_mac_path_still_uses_swift_helper(self):
        payload = {"kind": "image", "spans": [{"text": "mac text", "bounds": [0, 0, 1, 1]}]}
        with tempfile.TemporaryDirectory() as root, mock.patch.object(
            inputs.sys, "platform", "darwin"
        ), mock.patch.object(
            inputs.Path, "exists", return_value=True
        ), mock.patch(
            "taset_neo.mac_helpers.tools_installed", return_value=True
        ), mock.patch.object(
            inputs.subprocess, "run", return_value=completed(json.dumps(payload).encode())
        ) as run:
            _, kind, spans = inputs.read_input(self.write(root, "shot.png"))
        self.assertEqual(run.call_args[0][0][0], "/usr/bin/swift")
        self.assertEqual((kind, spans[0]["text"]), ("image", "mac text"))

    def test_non_windows_non_mac_reports_unavailable(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(
            inputs.sys, "platform", "linux"
        ):
            with self.assertRaisesRegex(ValueError, "unavailable"):
                inputs.read_input(self.write(root, "shot.png"))


@unittest.skipUnless(sys.platform == "win32", "Windows OCR needs native Windows")
class WindowsNative(unittest.TestCase):
    def render(self, root):
        script = Path(root) / "render.ps1"
        script.write_text(RENDER, encoding="utf-8")
        image = Path(root) / "synthetic.png"
        subprocess.run(
            [str(POWERSHELL), "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
             "Bypass", "-File", str(script), "-Out", str(image)],
            check=True,
            stdin=subprocess.DEVNULL,
            timeout=120,
        )
        return image

    def test_rendered_text_image_is_recognized_locally(self):
        with tempfile.TemporaryDirectory() as root:
            image = self.render(root)
            try:
                _, kind, spans = inputs.read_input(image)
                self.assertEqual(inputs.windows_ocr(pixels=image.read_bytes())["spans"][0]["text"], spans[0]["text"])
            except ValueError as error:
                if "no OCR language pack" in str(error):
                    self.skipTest(str(error))
                raise
        self.assertEqual(kind, "image")
        text = " ".join(s["text"] for s in spans).upper()
        for word in ("INVOICE", "4821", "APPROVED", "REFUND", "PENDING", "REVIEW"):
            self.assertIn(word, text)
        for span in spans:
            x, y, w, h = span["bounds"]
            self.assertTrue(0 <= x <= 1 and 0 <= y <= 1 and 0 < w <= 1 and 0 < h <= 1)

    def test_missing_image_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as root:
            bad = Path(root) / "broken.png"
            bad.write_bytes(b"not an image")
            with self.assertRaises(ValueError):
                inputs.read_input(bad)


if __name__ == "__main__":
    unittest.main()
