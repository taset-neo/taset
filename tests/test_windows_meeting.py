"""Windows meeting capture. Everything uses fakes: no audio device is ever opened."""
import contextlib
import importlib.util
import io
import json
import struct
import sys
import tempfile
import threading
import time
import unittest
import wave
import zlib
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from taset_neo import windows_meeting as meeting

NOW = datetime(2026, 11, 25, 12, 0, 0, tzinfo=timezone.utc)
WINDOWS = [{"window": 7, "pid": 42, "app": "zoom", "title": "Weekly sync"}]
SYSTEM_CHUNKS = [b"\x01\x00" * 960, b"\x02\x00" * 960]  # 480 stereo frames each @ 48 kHz
MIC_CHUNKS = [b"\x03\x00" * 160]  # 160 mono frames @ 16 kHz


class FakeStream:
    def __init__(self, pa, kwargs):
        self.pa, self.kwargs = pa, kwargs
        self.index = kwargs["input_device_index"]
        self.active = False
        self.stopped = self.closed = False

    def start_stream(self):
        if self.index in self.pa.fail_start:
            raise OSError("start failed")
        self.active = self.index not in self.pa.die_after_start
        for chunk in self.pa.chunks.get(self.index, []):
            frames = len(chunk) // (2 * self.kwargs["channels"])
            self.kwargs["stream_callback"](chunk, frames, {}, 0)

    def stop_stream(self):
        self.stopped = True
        self.active = False

    def close(self):
        self.closed = True

    def is_active(self):
        return self.active


class FakePA:
    DEVICES = {
        3: {"index": 3, "name": "Speakers (Test)", "maxInputChannels": 0, "defaultSampleRate": 48000.0},
        4: {
            "index": 4, "name": "Speakers (Test) [Loopback]", "maxInputChannels": 2,
            "defaultSampleRate": 48000.0, "isLoopbackDevice": True,
        },
        5: {"index": 5, "name": "Microphone (Test)", "maxInputChannels": 1, "defaultSampleRate": 16000.0},
    }

    def __init__(self, no_wasapi=False, loopbacks=(4,), default_input=5,
                 fail_open=(), fail_start=(), die_after_start=()):
        self.no_wasapi, self.default_input = no_wasapi, default_input
        self.loopbacks = [self.DEVICES[i] for i in loopbacks]
        self.fail_open, self.fail_start = set(fail_open), set(fail_start)
        self.die_after_start = set(die_after_start)
        self.chunks = {4: SYSTEM_CHUNKS, 5: MIC_CHUNKS}
        self.streams = []
        self.terminated = False

    def get_host_api_info_by_type(self, kind):
        if self.no_wasapi:
            raise OSError("Host API not found")
        return {"defaultOutputDevice": 3, "defaultInputDevice": self.default_input}

    def get_device_info_by_index(self, index):
        if index not in self.DEVICES:
            raise OSError("Invalid device")
        return dict(self.DEVICES[index])

    def get_loopback_device_info_generator(self):
        yield from self.loopbacks

    def get_sample_size(self, fmt):
        return 2

    def open(self, **kwargs):
        if kwargs["input_device_index"] in self.fail_open:
            raise OSError("open failed")
        stream = FakeStream(self, kwargs)
        self.streams.append(stream)
        return stream

    def terminate(self):
        self.terminated = True


class BlockingInput:
    """A stdin that never produces a line until released."""

    def __init__(self):
        self.release = threading.Event()

    def readline(self):
        self.release.wait(10)
        return ""


def audio_module(pa):
    return SimpleNamespace(PyAudio=lambda: pa, paWASAPI=13, paInt16=8, paContinue=0, paAbort=1)


def platform_for(pa=None, ocr=None, grab=None, audio=None, windows=None):
    pa = pa or FakePA()
    return SimpleNamespace(
        audio=audio or (lambda: audio_module(pa)),
        list_windows=lambda: WINDOWS if windows is None else windows,
        owns_window=lambda window, pid: (window, pid) == (7, 42),
        grab_png=grab or (lambda window: None),
        ocr=ocr or (lambda png: ""),
        now=lambda: NOW,
        screen_interval=0.01,
    )


class Base(unittest.TestCase):
    def run_main(self, argv, platform, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        if stdin is None:
            stdin = io.StringIO("\n")
        elif isinstance(stdin, BlockingInput):
            self.addCleanup(stdin.release.set)
        code = meeting.main(argv, platform=platform, stdin=stdin, stdout=out, stderr=err)
        events = [json.loads(line) for line in out.getvalue().splitlines()]
        return code, events, err.getvalue()

    def record(self, platform, folder, seconds="5", stdin=None):
        return self.run_main(["record", "7", "42", "zoom", seconds, str(folder)], platform, stdin)


class Processing(Base):
    def test_png_encoder_is_deterministic_and_drops_alpha(self):
        raw = bytes([10, 20, 30, 0, 40, 50, 60, 0, 70, 80, 90, 0, 100, 110, 120, 255])  # BGRA 2x2
        png = meeting.png_from_bgra(raw, 2, 2)
        self.assertEqual(png, meeting.png_from_bgra(raw, 2, 2))
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        pos, chunks = 8, {}
        while pos < len(png):
            size = struct.unpack(">I", png[pos : pos + 4])[0]
            tag, data = png[pos + 4 : pos + 8], png[pos + 8 : pos + 8 + size]
            crc = struct.unpack(">I", png[pos + 8 + size : pos + 12 + size])[0]
            self.assertEqual(crc, zlib.crc32(tag + data) & 0xFFFFFFFF)
            chunks[tag] = data
            pos += 12 + size
        self.assertEqual(struct.unpack(">IIBBBBB", chunks[b"IHDR"]), (2, 2, 8, 2, 0, 0, 0))
        rows = zlib.decompress(chunks[b"IDAT"])
        self.assertEqual(rows[0:7], bytes([0, 30, 20, 10, 60, 50, 40]))  # filter 0, RGB
        self.assertEqual(rows[7:14], bytes([0, 90, 80, 70, 120, 110, 100]))
        with self.assertRaises(ValueError):
            meeting.png_from_bgra(raw, 3, 2)

    def test_iso_uses_utc_milliseconds(self):
        self.assertEqual(meeting.iso(NOW), "2026-11-25T12:00:00.000Z")

    def test_track_timestamp_is_first_sample_and_file_is_written(self):
        out = io.StringIO()
        emitter = meeting.Emitter(out)
        with tempfile.TemporaryDirectory() as folder:
            track = meeting.Track("system", Path(folder) / "s.wav", 2, 48000, 2, emitter, lambda: NOW)
            self.assertTrue(track.feed(SYSTEM_CHUNKS[0], 480))
            self.assertTrue(track.feed(SYSTEM_CHUNKS[1], 480))
            track.close()
            track.close()  # idempotent
            with wave.open(str(Path(folder) / "s.wav")) as wav:
                self.assertEqual((wav.getnchannels(), wav.getframerate(), wav.getnframes()), (2, 48000, 960))
                self.assertEqual(wav.readframes(960), b"".join(SYSTEM_CHUNKS))
        events = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(
            events, [{"type": "track", "track": "system", "captured_at": "2026-11-25T11:59:59.990Z"}]
        )

    def test_unwritable_audio_fails_loudly_and_close_is_safe(self):
        class FullDisk(io.BytesIO):
            def write(self, data):
                raise OSError("disk full")

        track = meeting.Track(
            "system", Path("unused.wav"), 2, 48000, 2, meeting.Emitter(io.StringIO()),
            lambda: NOW, opener=lambda path: FullDisk(),
        )
        track.feed(SYSTEM_CHUNKS[0], 480)
        self.assertTrue(track.failed.wait(5))
        self.assertIn("disk full", track.error)
        self.assertFalse(track.feed(SYSTEM_CHUNKS[1], 480))
        track.close()

    def test_emitter_stops_after_finish_and_when_consumer_leaves(self):
        out = io.StringIO()
        emitter = meeting.Emitter(out)
        self.assertTrue(emitter.finish())
        self.assertFalse(emitter.emit("screen", text="late", captured_at="x"))
        self.assertEqual(out.getvalue(), '{"type": "finished"}\n')

        class Gone(io.StringIO):
            def write(self, data):
                raise BrokenPipeError

        seen = []
        broken = meeting.Emitter(Gone())
        broken.on_broken = lambda: seen.append(True)
        self.assertFalse(broken.emit("ready"))
        self.assertEqual(seen, [True])

    def test_ocr_png_passes_image_only_through_memory(self):
        result = {"kind": "image", "spans": [{"text": " Total "}, {"text": ""}, {"text": "42"}]}
        with mock.patch("taset_neo.inputs.windows_ocr", return_value=result) as ocr:
            self.assertEqual(meeting.ocr_png(b"PNGDATA"), "Total\n42")
        ocr.assert_called_once_with(pixels=b"PNGDATA")


class Session(Base):
    def test_newline_and_eof_stop_a_full_session(self):
        for label, stdin in (("newline", io.StringIO("\n")), ("eof", io.StringIO(""))):
            with self.subTest(label), tempfile.TemporaryDirectory() as folder:
                pa = FakePA()
                code, events, err = self.record(platform_for(pa), folder, stdin=stdin)
                self.assertEqual(code, 0, err)
                self.assertEqual(events[0], {"type": "ready"})
                self.assertEqual(events[-1], {"type": "finished"})
                tracks = {e["track"]: e["captured_at"] for e in events if e["type"] == "track"}
                self.assertEqual(
                    tracks,
                    {"system": "2026-11-25T11:59:59.990Z", "microphone": "2026-11-25T11:59:59.990Z"},
                )
                self.assertEqual(len(events), 4)
                with wave.open(str(Path(folder) / "system.wav")) as wav:
                    self.assertEqual((wav.getnchannels(), wav.getframerate(), wav.getnframes()), (2, 48000, 960))
                    self.assertEqual(wav.readframes(960), b"".join(SYSTEM_CHUNKS))
                with wave.open(str(Path(folder) / "microphone.wav")) as wav:
                    self.assertEqual((wav.getnchannels(), wav.getframerate(), wav.getnframes()), (1, 16000, 160))
                self.assertIn("WHOLE", err)
                self.assertIn("NOT application-scoped", err)
                system, mic = pa.streams
                self.assertEqual((system.index, mic.index), (4, 5))  # loopback of default output, default mic
                for stream in pa.streams:
                    self.assertTrue(stream.kwargs["input"])
                    self.assertFalse(stream.kwargs["start"])
                    self.assertTrue(stream.stopped and stream.closed)
                self.assertTrue(pa.terminated)

    def test_duration_ends_session_without_stdin(self):
        with tempfile.TemporaryDirectory() as folder:
            started = time.monotonic()
            code, events, err = self.record(platform_for(), folder, "0.3", BlockingInput())
            self.assertEqual(code, 0, err)
            self.assertEqual(events[-1], {"type": "finished"})
            self.assertGreaterEqual(time.monotonic() - started, 0.25)
            self.assertLess(time.monotonic() - started, 5)

    def test_silent_system_output_warns_but_still_succeeds(self):
        pa = FakePA()
        pa.chunks = {5: MIC_CHUNKS}  # loopback delivers nothing while nothing plays
        with tempfile.TemporaryDirectory() as folder:
            code, events, err = self.record(platform_for(pa), folder)
            self.assertEqual(code, 0, err)
            self.assertEqual([e["track"] for e in events if e["type"] == "track"], ["microphone"])
            self.assertIn("no system samples", err)

    def test_existing_output_is_never_overwritten_or_probed(self):
        calls = []
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "system.wav"
            target.write_bytes(b"keep")
            platform = platform_for(audio=lambda: calls.append(1))
            code, events, err = self.record(platform, folder)
            self.assertEqual((code, events, calls), (1, [], []))
            self.assertIn("already exists", err)
            self.assertEqual(target.read_bytes(), b"keep")

    def test_failed_devices_clean_up_and_never_report_ready(self):
        cases = [
            ("no wasapi", FakePA(no_wasapi=True), "WASAPI", True, []),
            ("no loopback", FakePA(loopbacks=()), "loopback", True, []),
            ("no microphone", FakePA(default_input=-1), "microphone", True, []),
            ("mic cannot open", FakePA(fail_open={5}), "open failed", True, []),
            ("system cannot open", FakePA(fail_open={4}), "open failed", True, []),
        ]
        for label, pa, message, files_removed, expected in cases:
            with self.subTest(label), tempfile.TemporaryDirectory() as folder:
                code, events, err = self.record(platform_for(pa), folder)
                self.assertEqual((code, events), (1, expected))
                self.assertIn(message, err)
                self.assertIn("could not start", err)
                self.assertEqual(list(Path(folder).iterdir()), [])
                self.assertTrue(pa.terminated)
                for stream in pa.streams:
                    self.assertTrue(stream.closed)
        with tempfile.TemporaryDirectory() as folder:
            pa = FakePA(default_input=-1)
            self.record(platform_for(pa), folder)
            self.assertEqual(pa.streams, [])  # refused before any stream was opened

    def test_start_failure_closes_every_stream_and_has_no_finished(self):
        pa = FakePA(fail_start={5})
        with tempfile.TemporaryDirectory() as folder:
            code, events, err = self.record(platform_for(pa), folder)
            self.assertEqual(code, 1)
            self.assertEqual(events[0], {"type": "ready"})
            self.assertNotIn("finished", [e["type"] for e in events])
            self.assertIn("could not start", err)
            # a half-started session leaves no partial recordings behind
            self.assertEqual(list(Path(folder).iterdir()), [])
            self.assertTrue(all(s.closed for s in pa.streams) and pa.terminated)

    def test_loopback_gap_preserves_wall_time(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "system.wav"
            track = meeting.Track("system", path, 1, 16000, 2, meeting.Emitter(io.StringIO()), lambda: NOW)
            with mock.patch.object(meeting.time, "monotonic", side_effect=[100, 101]):
                track.feed(bytes(320), 160)
                track.feed(bytes(320), 160)
            track.close()
            with wave.open(str(path), "rb") as result:
                self.assertEqual(result.getnframes(), 16160)

    def test_missing_audio_library_is_reported(self):
        def missing():
            raise meeting.AudioError("PyAudioWPatch is not installed (pip install PyAudioWPatch)")

        with tempfile.TemporaryDirectory() as folder:
            code, events, err = self.record(platform_for(audio=missing), folder)
            self.assertEqual((code, events), (1, []))
            self.assertIn("PyAudioWPatch", err)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_stream_dying_mid_session_is_an_error_not_finished(self):
        pa = FakePA(die_after_start={5})
        with tempfile.TemporaryDirectory() as folder:
            code, events, err = self.record(platform_for(pa), folder, "5", BlockingInput())
            self.assertEqual(code, 1)
            self.assertEqual(events[0], {"type": "ready"})
            self.assertNotIn("finished", [e["type"] for e in events])
            self.assertIn("microphone", err)
            self.assertTrue(all(s.closed for s in pa.streams) and pa.terminated)
            self.assertTrue((Path(folder) / "system.wav").is_file())  # captured audio is kept


class Screen(Base):
    def test_only_changed_text_from_the_selected_window_is_emitted(self):
        grabbed, recognized = [], []
        frames = iter([b"A", b"A", b"A  ", b"B"])

        def grab(window):
            grabbed.append(window)
            return next(frames, b"B")

        def ocr(png):
            recognized.append(png)
            return png.decode()

        with tempfile.TemporaryDirectory() as folder:
            code, events, err = self.record(
                platform_for(ocr=ocr, grab=grab), folder, "0.4", BlockingInput()
            )
        self.assertEqual(code, 0, err)
        screens = [e for e in events if e["type"] == "screen"]
        self.assertEqual([e["text"] for e in screens], ["A", "B"])
        self.assertTrue(all(e["captured_at"] == "2026-11-25T12:00:00.000Z" for e in screens))
        self.assertEqual(set(grabbed), {7})
        self.assertEqual(recognized, [b"A", b"A  ", b"B"])
        self.assertEqual(events[-1], {"type": "finished"})
        self.assertNotIn("screen", [e["type"] for e in events[events.index({"type": "finished"}) :]])

    def test_blank_window_emits_nothing_and_skips_ocr(self):
        called = []
        with tempfile.TemporaryDirectory() as folder:
            code, events, err = self.record(
                platform_for(grab=lambda w: None, ocr=lambda p: called.append(p) or "x"),
                folder, "0.2", BlockingInput(),
            )
        self.assertEqual(code, 0, err)
        self.assertEqual(called, [])
        self.assertFalse([e for e in events if e["type"] == "screen"])

    def test_ocr_failure_disables_screen_text_but_audio_completes(self):
        attempts = []

        def broken(png):
            attempts.append(1)
            raise ValueError("no OCR language pack")

        with tempfile.TemporaryDirectory() as folder:
            code, events, err = self.record(
                platform_for(grab=lambda w: b"png", ocr=broken), folder, "0.4", BlockingInput()
            )
            self.assertEqual(code, 0, err)
            self.assertEqual(events[-1], {"type": "finished"})
            self.assertTrue((Path(folder) / "system.wav").is_file())
        self.assertEqual(len(attempts), meeting.SCREEN_FAILURE_LIMIT)
        self.assertIn("no OCR language pack", err)
        self.assertIn("screen text is off", err)


class Interface(Base):
    def test_list_prints_the_documented_shape_without_touching_audio(self):
        audio_calls = []
        platform = platform_for(audio=lambda: audio_calls.append(1))
        code, _, err = self.run_main(["list"], platform)
        self.assertEqual((code, audio_calls), (0, []))
        out = io.StringIO()
        meeting.main(["list"], platform=platform, stdout=out, stderr=io.StringIO())
        items = json.loads(out.getvalue())
        self.assertEqual(items, WINDOWS)
        self.assertEqual(set(items[0]), {"window", "pid", "app", "title"})
        self.assertIsInstance(items[0]["window"], int)
        self.assertIsInstance(items[0]["pid"], int)

    def test_invalid_arguments_and_stale_window_are_rejected_before_audio(self):
        calls = []
        platform = platform_for(audio=lambda: calls.append(1))
        with tempfile.TemporaryDirectory() as folder:
            for argv in (
                ["record", "0", "42", "zoom", "5", folder],
                ["record", "7", "0", "zoom", "5", folder],
                ["record", "7", "42", " ", "5", folder],
                ["record", "7", "42", "zoom", "0", folder],
                ["record", "7", "42", "zoom", "nan", folder],
                ["record", "7", "42", "zoom", "999999", folder],
            ):
                with self.subTest(argv=argv):
                    self.assertEqual(self.run_main(argv, platform)[0], 2)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(self.run_main(["record", "x", "42", "zoom", "5", folder], platform)[0], 2)
                self.assertEqual(self.run_main([], platform)[0], 2)
            code, events, err = self.run_main(["record", "8", "42", "zoom", "5", folder], platform)
            self.assertEqual((code, events), (1, []))
            self.assertIn("not an open window", err)
        self.assertEqual(calls, [])

    def test_non_windows_reports_unsupported(self):
        with mock.patch.object(meeting.sys, "platform", "darwin"):
            out, err = io.StringIO(), io.StringIO()
            self.assertEqual(meeting.main(["list"], stdout=out, stderr=err), 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("Windows", err.getvalue())

    def test_help_states_output_is_whole_device_not_application_scoped(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(meeting.main(["--help"]), 0)
        text = " ".join(out.getvalue().split())
        self.assertIn("WHOLE selected/default OUTPUT DEVICE", text)
        self.assertIn("NOT application-scoped", text)
        self.assertIn("WHOLE", meeting.__doc__)

    def test_module_import_loads_no_audio_stack(self):
        self.assertNotIn("pyaudiowpatch", meeting.__dict__)
        self.assertNotIn("pyaudio", meeting.__dict__)


class DeviceResolution(unittest.TestCase):
    def test_default_output_resolves_to_its_loopback_and_default_mic(self):
        pa = FakePA()
        loopback, mic = meeting.resolve_devices(pa, audio_module(pa))
        self.assertEqual((loopback["index"], mic["index"]), (4, 5))
        self.assertEqual(pa.streams, [])  # resolution opens nothing

    def test_default_output_that_is_already_loopback_is_used_directly(self):
        pa = FakePA()
        pa.DEVICES = {**FakePA.DEVICES, 3: FakePA.DEVICES[4]}
        loopback, _ = meeting.resolve_devices(pa, audio_module(pa))
        self.assertEqual(loopback["index"], 4)

    def test_unrecordable_device_is_refused(self):
        pa = FakePA()
        pa.DEVICES = {**FakePA.DEVICES, 5: {**FakePA.DEVICES[5], "maxInputChannels": 0}}
        with self.assertRaisesRegex(meeting.AudioError, "cannot be recorded"):
            meeting.resolve_devices(pa, audio_module(pa))


@unittest.skipUnless(sys.platform == "win32", "needs native Windows")
class WindowsEnumeration(unittest.TestCase):
    """Real Win32 window enumeration. Never loads an audio stack or opens a device."""

    def test_list_reads_window_metadata_only(self):
        before = "pyaudiowpatch" in sys.modules
        with mock.patch.object(meeting, "load_audio", side_effect=AssertionError("audio touched")):
            out = io.StringIO()
            self.assertEqual(meeting.main(["list"], stdout=out, stderr=io.StringIO()), 0)
        windows = json.loads(out.getvalue())
        self.assertEqual("pyaudiowpatch" in sys.modules, before)
        for item in windows:
            self.assertEqual(set(item), {"window", "pid", "app", "title"})
            self.assertGreater(item["window"], 0)
            self.assertGreater(item["pid"], 0)
            self.assertTrue(item["title"].strip() and item["app"])
        self.assertEqual(len({item["window"] for item in windows}), len(windows))

    def test_ownership_check_matches_enumeration(self):
        windows = meeting.enumerate_windows()
        if not windows:
            self.skipTest("no visible windows in this session")
        first = windows[0]
        self.assertTrue(meeting.window_owned_by(first["window"], first["pid"]))
        self.assertFalse(meeting.window_owned_by(first["window"], first["pid"] + 1))


@unittest.skipUnless(
    sys.platform == "win32" and importlib.util.find_spec("pyaudiowpatch"),
    "needs Windows with PyAudioWPatch installed",
)
class WindowsDeviceEnumeration(unittest.TestCase):
    def test_default_devices_resolve_without_opening_any_stream(self):
        audio = meeting.load_audio()
        pa = audio.PyAudio()
        try:
            with mock.patch.object(pa, "open", side_effect=AssertionError("stream opened")):
                try:
                    loopback, mic = meeting.resolve_devices(pa, audio)
                except meeting.AudioError as error:
                    self.skipTest(str(error))
            self.assertTrue(loopback.get("isLoopbackDevice"))
            self.assertGreaterEqual(mic["maxInputChannels"], 1)
        finally:
            pa.terminate()


if __name__ == "__main__":
    unittest.main()
