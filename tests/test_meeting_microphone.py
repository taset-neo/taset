"""Capturing a meeting without the microphone: nothing about the microphone is touched, recorded,
indexed or warned about. Synthetic only: no device is opened and no permission is requested."""
import io
import json
import stat
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from taset_neo import cli, health, meeting, windows_meeting
from taset_neo.store import Store
from test_windows_meeting import FakePA, Base, platform_for

START = "2026-11-25T12:00:00+00:00"
WINDOW = {"window": 7, "pid": 42, "app": "zoom", "title": "Weekly sync"}


def decode(path):
    return {"spans": [{"text": "Atlas " + path.stem, "start_ms": 0}]}


class WindowsWithoutMicrophone(Base):
    def test_no_input_device_is_looked_up_opened_or_written(self):
        class NoInput(FakePA):
            def get_host_api_info_by_type(self, kind):
                return {"defaultOutputDevice": 3}  # a machine with no microphone at all

            def get_device_info_by_index(self, index):
                assert index != 5, "the microphone device was inspected"
                return super().get_device_info_by_index(index)

        pa = NoInput()
        with tempfile.TemporaryDirectory() as folder:
            code, events, err = self.run_main(
                ["record", "7", "42", "zoom", "5", folder, "--no-microphone"], platform_for(pa))
            self.assertEqual(code, 0, err)
            self.assertEqual([s.index for s in pa.streams], [4])
            self.assertEqual([e["track"] for e in events if e["type"] == "track"], ["system"])
            self.assertEqual(events[-1], {"type": "finished"})
            self.assertEqual(sorted(p.name for p in Path(folder).iterdir()), ["system.wav"])
            self.assertNotIn("microphone.wav", err.replace("microphone excluded", ""))
            self.assertIn("microphone excluded", err)
            self.assertNotIn("no microphone samples", err)

    def test_default_still_records_both_tracks(self):
        pa = FakePA()
        with tempfile.TemporaryDirectory() as folder:
            code, events, err = self.run_main(["record", "7", "42", "zoom", "5", folder], platform_for(pa))
            self.assertEqual(code, 0, err)
            self.assertEqual([s.index for s in pa.streams], [4, 5])
            self.assertTrue((Path(folder) / "microphone.wav").is_file())

    def test_an_old_microphone_file_is_not_a_conflict_when_excluded(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "microphone.wav").write_bytes(b"keep")
            code, _, err = self.run_main(["record", "7", "42", "zoom", "5", folder, "--no-microphone"],
                                         platform_for(FakePA()))
            self.assertEqual(code, 0, err)
            self.assertEqual((Path(folder) / "microphone.wav").read_bytes(), b"keep")

    def test_device_resolution_skips_the_input_side(self):
        pa = FakePA(default_input=-1)
        audio = windows_meeting.SimpleNamespace(paWASAPI=13)
        loopback, mic = windows_meeting.resolve_devices(pa, audio, microphone=False)
        self.assertEqual((loopback["index"], mic), (4, None))
        with self.assertRaises(windows_meeting.AudioError):
            windows_meeting.resolve_devices(pa, audio)


class IndexAndHealth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "home", "t")
        self.addCleanup(self.store.db.close)

    def folder(self, name, microphone, events, wavs):
        path = self.root / name
        path.mkdir()
        meta = {"format": 1, "app": "Call", "id": name}
        if microphone is not None:
            meta["microphone"] = microphone
        (path / "session.json").write_text(json.dumps(meta))
        (path / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
        for track in wavs:
            (path / (track + ".wav")).write_bytes(b"x" * 100)
        return path

    def finished(self, *names):
        info = {"samples": 16000, "offset_ms": 0, "gap_filled_ms": 0}
        return {"type": "finished", "started_at": START, "ended_at": "2026-11-25T12:00:20+00:00",
                "duration_ms": 20000, "reason": "seconds", "error": None, "tracks": {n: dict(info) for n in names}}

    def test_output_only_session_is_complete_with_no_microphone_warning(self):
        path = self.folder("out", False, [{"type": "screen", "text": "Agenda", "captured_at": START},
                                          self.finished("system")], ["system"])
        result = meeting.index(self.store, path, decode)
        self.assertEqual(result["warnings"], [])
        self.assertEqual(len(result["sources"]), 2)  # screen + system only
        (rec,) = health.captures(self.store)["captures"]
        self.assertEqual((rec["state"], rec["level"], rec["warnings"]), ("complete", "ok", []))
        self.assertFalse(rec["microphone"])
        self.assertEqual(list(rec["tracks"]), ["system"])
        self.assertEqual(rec["indexed"], ["screen", "system"])
        self.assertEqual([i["channel"] for i in self.store.search("Atlas")["items"] if i["channel"] == "microphone"], [])

    def test_a_stray_microphone_file_is_never_indexed_when_excluded(self):
        path = self.folder("stray", False, [self.finished("system")], ["system", "microphone"])
        seen = []
        meeting.index(self.store, path, lambda p: (seen.append(p.name), decode(p))[1])
        self.assertEqual(seen, ["system.wav"])

    def test_windows_style_output_only_marker(self):
        path = self.folder("win", False, [{"type": "track", "track": "system", "captured_at": START},
                                          {"type": "finished"}], ["system"])
        meeting.index(self.store, path, decode)
        (rec,) = health.captures(self.store)["captures"]
        self.assertEqual((rec["state"], rec["warnings"]), ("complete", []))

    def test_earlier_recordings_keep_both_tracks_and_their_warnings(self):
        for flag in (None, True):
            with self.subTest(flag=flag):
                path = self.folder(f"old{flag}", flag, [self.finished("system", "microphone")], ["system"])
                result = meeting.index(self.store, path, decode)
                self.assertIn("microphone: the audio file is missing" if False else "microphone: no audio samples",
                              result["warnings"])
        records = health.captures(self.store)["captures"]
        self.assertTrue(all(r["microphone"] for r in records))
        self.assertTrue(all(any("microphone" in w for w in r["warnings"]) for r in records))

    def test_missing_system_audio_is_still_reported_when_output_only(self):
        path = self.folder("silent", False, [{"type": "screen", "text": "Agenda", "captured_at": START},
                                             self.finished("system")], [])
        meeting.index(self.store, path, decode)
        (rec,) = health.captures(self.store)["captures"]
        self.assertTrue(any("system" in w for w in rec["warnings"]))
        self.assertFalse(any("microphone" in w for w in rec["warnings"]))


class RecordAndCommandLine(unittest.TestCase):
    """The Python side, against a stand-in recorder that records its arguments."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "home", "t")
        self.addCleanup(self.store.db.close)
        self.fake = self.root / "recorder.py"
        self.fake.write_text(textwrap.dedent("""
            import json, sys
            folder = sys.argv[-1] if not sys.argv[-1].startswith("--") else sys.argv[-2]
            args = sys.argv[1:]
            open(folder + "/argv.json", "w").write(json.dumps(args))
            print(json.dumps({"type": "ready"}), flush=True)
            print(json.dumps({"type": "finished", "started_at": "%s", "tracks": {"system": {"samples": 0}}}), flush=True)
            """ % START))
        patch = mock.patch.object(meeting, "backend", lambda: [sys.executable, str(self.fake), "record"])
        patch.start()
        self.addCleanup(patch.stop)

    def run_record(self, **kw):
        out = self.root / "out"
        out.mkdir(exist_ok=True)
        notes = []
        result = meeting.record(self.store, WINDOW, 5, out, status=notes.append, **kw)
        folder = Path(result["directory"])
        return folder, json.loads((folder / "argv.json").read_text()), json.loads((folder / "session.json").read_text()), notes

    def test_default_passes_no_flag_and_remembers_both_tracks(self):
        _, argv, meta, notes = self.run_record()
        self.assertNotIn("--no-microphone", argv)
        self.assertTrue(meta["microphone"])
        self.assertFalse(any("microphone off" in n for n in notes))

    def test_excluding_the_microphone_reaches_the_recorder_and_the_record(self):
        folder, argv, meta, notes = self.run_record(microphone=False)
        self.assertIn("--no-microphone", argv)
        self.assertIs(meta["microphone"], False)
        self.assertTrue(any("microphone off" in n for n in notes))
        self.assertFalse((folder / "microphone.wav").exists())

    def test_command_line_flag_and_consent_text(self):
        parser = cli.parser()
        args = parser.parse_args(["meeting", "record", "7", str(self.root), "--no-microphone"])
        self.assertTrue(args.no_microphone)
        self.assertFalse(parser.parse_args(["meeting", "record", "7", str(self.root)]).no_microphone)
        asked = []
        for flag in (True, False):
            args.no_microphone = flag
            err = io.StringIO()
            with mock.patch.object(meeting, "windows", lambda: [WINDOW]), \
                    mock.patch.object(sys, "stdin", mock.Mock(isatty=lambda: True)), \
                    mock.patch("builtins.input", return_value="no"), redirect_stderr(err):
                self.assertEqual(meeting.dispatch(self.store, args), {"status": "cancelled"})
            asked.append(err.getvalue())
        self.assertIn("output audio only", asked[0])
        self.assertIn("never opened", asked[0])
        self.assertIn("your microphone and output audio", asked[1])
        self.assertNotIn("never opened", asked[1])


if __name__ == "__main__":
    unittest.main()
