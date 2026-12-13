"""Opt-in selected-window keyframes for the Windows meeting backend (synthetic, runs on any OS)."""
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

from taset_neo import windows_meeting as meeting
from test_windows_meeting import Base, BlockingInput, platform_for


def png(n):
    return meeting.png_from_bgra(bytes([n, n, n, 255]) * 4, 2, 2)


def sequence(images):
    items = list(images)
    state = {"i": 0}

    def grab(window):
        image = items[min(state["i"], len(items) - 1)]
        state["i"] += 1
        return image

    return grab


class Keyframes(Base):
    def run_frames(self, folder, grab, ocr=None, flag=True, seconds="0.5", platform=None):
        platform = platform or platform_for(grab=grab, ocr=ocr or (lambda p: ""))
        argv = ["record", "7", "42", "zoom", seconds, str(folder)] + (["--save-frames"] if flag else [])
        return self.run_main(argv, platform, BlockingInput())

    def test_off_by_default_saves_nothing_and_emits_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            code, events, err = self.run_frames(folder, sequence([png(1), png(2)]), flag=False)
            self.assertEqual(code, 0, err)
            self.assertFalse([e for e in events if e["type"] == "keyframe"])
            self.assertEqual(sorted(p.name for p in Path(folder).iterdir()), ["microphone.wav", "system.wav"])

    def test_changed_images_saved_even_without_text_and_before_screen(self):
        grabbed = [png(1), png(1), png(2)]
        with tempfile.TemporaryDirectory() as folder:
            code, events, err = self.run_frames(
                folder, sequence(grabbed), ocr=lambda p: "same words" if p == grabbed[0] else ""
            )
            self.assertEqual(code, 0, err)
            frames = [e for e in events if e["type"] == "keyframe"]
            self.assertEqual([f["file"] for f in frames], ["frame-000001.png", "frame-000002.png"])
            self.assertTrue(all(f["captured_at"].endswith("Z") for f in frames))
            kinds = [e["type"] for e in events]
            self.assertLess(kinds.index("keyframe"), kinds.index("screen"))
            self.assertEqual((Path(folder) / "frame-000001.png").read_bytes(), grabbed[0])
            self.assertEqual((Path(folder) / "frame-000002.png").read_bytes(), grabbed[2])
            if sys.platform != "win32":
                mode = stat.S_IMODE((Path(folder) / "frame-000001.png").stat().st_mode)
                self.assertEqual(mode, 0o600)
            self.assertEqual(events[-1], {"type": "finished"})
            self.assertFalse([p for p in Path(folder).iterdir() if p.name.endswith(".part")])

    def test_no_capture_when_window_not_owned(self):
        calls = []
        platform = platform_for(grab=lambda w: calls.append(1) or png(1))
        # owned for the record() check, lost after the first grab: that frame must not be kept
        platform.owns_window = lambda window, pid, state={"n": 0}: (state.__setitem__("n", state["n"] + 1) or state["n"] <= 2)
        with tempfile.TemporaryDirectory() as folder:
            code, events, err = self.run_frames(folder, None, platform=platform)
            self.assertEqual(code, 0, err)
            self.assertFalse([e for e in events if e["type"] == "keyframe"])
            self.assertFalse(list(Path(folder).glob("frame-*")))

    def test_never_overwrites_or_follows_symlinks(self):
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as other:
            secret = Path(other) / "secret"
            secret.write_text("keep")
            (Path(folder) / "frame-000001.png").write_bytes(b"old")
            try:
                os.symlink(secret, Path(folder) / "frame-000002.png")
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            store = meeting.FrameStore(folder)
            self.assertEqual(store.save(png(1), None), "frame-000003.png")
            self.assertEqual((Path(folder) / "frame-000001.png").read_bytes(), b"old")
            self.assertEqual(secret.read_text(), "keep")

    def test_symlinked_directory_is_refused(self):
        with tempfile.TemporaryDirectory() as real, tempfile.TemporaryDirectory() as parent:
            link = Path(parent) / "link"
            try:
                os.symlink(real, link, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            code, events, err = self.run_frames(link, sequence([png(1)]))
            self.assertEqual(code, 1)
            self.assertIn("keyframes refused", err)

    def test_caps_warn_and_audio_continues(self):
        with tempfile.TemporaryDirectory() as folder:
            err = []

            class Sink:
                def write(self, text):
                    err.append(text)

                def flush(self):
                    pass

            count = meeting.FrameStore(folder, max_count=1)
            self.assertIsNotNone(count.save(png(1), Sink()))
            self.assertIsNone(count.save(png(2), Sink()))
            self.assertIn("limit reached", "".join(err))
            self.assertIsNone(meeting.FrameStore(folder, max_bytes=5).save(png(3), Sink()))
            self.assertIsNone(meeting.FrameStore(folder, budget=5).save(png(4), Sink()))
            self.assertEqual(meeting.FRAME_BUDGET_BYTES, 128 * 1024 * 1024)

    def test_limit_during_record_keeps_audio_and_text(self):
        store_init = meeting.FrameStore.__init__
        meeting.FrameStore.__init__ = lambda self, folder: store_init(self, folder, max_count=1)
        self.addCleanup(setattr, meeting.FrameStore, "__init__", store_init)
        with tempfile.TemporaryDirectory() as folder:
            code, events, err = self.run_frames(
                folder, sequence([png(1), png(2), png(3)]), ocr=lambda p: "text " + str(len(p) % 97)
            )
            self.assertEqual(code, 0, err)
            self.assertEqual(len([e for e in events if e["type"] == "keyframe"]), 1)
            self.assertIn("storage limit reached", err)
            self.assertEqual(events[-1], {"type": "finished"})
            self.assertTrue((Path(folder) / "system.wav").is_file())


if __name__ == "__main__":
    unittest.main()
