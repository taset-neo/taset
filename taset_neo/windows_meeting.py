"""Windows native live meeting capture backend (JSONL over stdout).

    list                                            -> JSON [{window, pid, app, title}]
    record WINDOW_ID PID APP SECONDS DIRECTORY [--save-frames] [--no-microphone]
                                                    -> JSONL events until stopped

AUDIO SCOPE. ``system.wav`` is the WHOLE default OUTPUT DEVICE captured through
WASAPI loopback: everything playing on the selected/default speakers or headphones
(the meeting, but also music, notifications, other apps). It is NOT application-scoped,
and WINDOW_ID/PID/APP do not filter it. ``microphone.wav`` is the default INPUT device,
recorded separately unless ``--no-microphone`` is given: then no input device is looked up, opened or
asked about, and no ``microphone.wav`` or microphone ``track`` event is ever produced. Loopback may deliver no samples during silence. The WAV writer fills extended gaps
between callbacks, and captured_at anchors its first sample to the session clock.

SCREEN TEXT. Only the selected window is read: PrintWindow renders that one window into
a private bitmap (no screen/desktop DC, no whole-screen screenshot), the PNG is piped to Windows OCR in memory. Minimized, protected or GPU-only
windows may render blank; then no ``screen`` event is emitted.

KEYFRAMES (opt-in, off by default). With the trailing ``--save-frames`` flag, each sampled
selected-window image that differs from the last saved one is kept as a private numbered
``frame-000001.png`` in DIRECTORY (flat, mode 0600, written atomically, never overwritten,
never through a symlink), even when OCR finds no text. Window ownership is checked before
and after the grab. Caps: FRAME_MAX_BYTES per image, FRAME_MAX_COUNT images and
FRAME_BUDGET_BYTES (128 MiB) in total; reaching one warns on stderr and stops saving
frames while audio and screen text continue. No video is ever recorded.

stdout carries one JSON object per line and nothing else:
    {"type":"ready"}                                  devices opened, capture beginning
    {"type":"track","track":"system"|"microphone","captured_at":ISO}
    {"type":"keyframe","file":"frame-000001.png","captured_at":ISO}
                                                      only with --save-frames; precedes its screen text
    {"type":"screen","text":...,"captured_at":ISO}    only when the window text changed
    {"type":"finished"}                               clean end (no error)
Errors go to stderr with a non-zero exit code (1 runtime, 2 usage/unsupported) and no
``finished`` event. Capture stops on a stdin line, stdin EOF, or after SECONDS.

Requires (Windows only): PyAudioWPatch (WASAPI loopback fork of PyAudio), imported lazily
so ``list`` and the tests never load an audio stack.
"""
import argparse
import functools
import hashlib
import json
import os
import queue
import struct
import sys
import threading
import time
import wave
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

SYSTEM_FILE = "system.wav"
MICROPHONE_FILE = "microphone.wav"
SCREEN_INTERVAL = 15.0
SCREEN_FAILURE_LIMIT = 3
MAX_SECONDS = 4 * 3600
MAX_TEXT = 20000
MAX_PIXELS = 36_000_000
FRAME_MAX_BYTES = 8 * 1024 * 1024
FRAME_MAX_COUNT = 5000
FRAME_BUDGET_BYTES = 128 * 1024 * 1024
FRAMES_PER_BUFFER = 1024
QUEUE_CHUNKS = 4000
OUTPUT_SCOPE_ONLY = (
    "system.wav records the WHOLE selected/default OUTPUT DEVICE through WASAPI "
    "loopback (everything playing on it); it is NOT application-scoped and does not "
    "follow WINDOW_ID, PID or APP."
)
OUTPUT_SCOPE = OUTPUT_SCOPE_ONLY + " microphone.wav records the default input device."


class AudioError(RuntimeError):
    pass


class UnsupportedPlatform(RuntimeError):
    pass


def iso(moment):
    stamp = moment.astimezone(timezone.utc).isoformat(timespec="milliseconds")
    return stamp.replace("+00:00", "Z")


def say(stream, message):
    try:
        stream.write(message + "\n")
        stream.flush()
    except (OSError, ValueError):
        pass


class Emitter:
    """Thread-safe JSONL writer. After finish() nothing else is written."""

    def __init__(self, stream):
        self.stream = stream
        self.lock = threading.Lock()
        self.closed = False
        self.on_broken = None

    def emit(self, kind, **fields):
        with self.lock:
            if self.closed:
                return False
            try:
                self.stream.write(json.dumps({"type": kind, **fields}) + "\n")
                self.stream.flush()
            except (OSError, ValueError):
                self.closed = True
                if self.on_broken:
                    self.on_broken()
                return False
            return True

    def finish(self):
        done = self.emit("finished")
        with self.lock:
            self.closed = True
        return done


# ---------------------------------------------------------------- audio

class Track:
    """One WAV file fed from a PortAudio callback through a writer thread.

    The callback only enqueues; disk writes and the ``track`` event happen on the
    writer thread. Any lost or unwritable audio marks the track failed (never silent).
    """

    def __init__(self, name, path, channels, rate, width, emitter, now, opener=None):
        self.name, self.path = name, Path(path)
        self.rate, self.channels = rate, channels
        self.emitter, self.now = emitter, now
        self.first = None
        self.first_tick = None
        self.frames = 0
        self.glitches = 0
        self.error = None
        self.failed = threading.Event()
        self.closed = False
        self.queue = queue.Queue(maxsize=QUEUE_CHUNKS)
        self.file = (opener or (lambda p: open(p, "xb")))(self.path)
        try:
            self.wav = wave.open(self.file, "wb")
            self.wav.setnchannels(channels)
            self.wav.setsampwidth(width)
            self.wav.setframerate(rate)
        except Exception:
            self.file.close()
            raise
        self.width = width
        self.thread = threading.Thread(target=self.drain, daemon=True)
        self.thread.start()

    def fail(self, message):
        if self.error is None:
            self.error = message
        self.failed.set()

    def feed(self, data, frame_count, status=0):
        """PortAudio callback thread. Returns False to abort the stream."""
        if self.failed.is_set():
            return False
        if status:
            self.glitches += 1
        tick = time.monotonic() - frame_count / self.rate
        stamp = None
        if self.first is None:
            self.first_tick = tick
            stamp = self.now() - timedelta(seconds=frame_count / self.rate)
            self.first = stamp
        try:
            self.queue.put_nowait((stamp, tick - self.first_tick, bytes(data)))
        except queue.Full:
            self.fail("writer fell behind and audio would have been lost")
            return False
        return True

    def drain(self):
        while True:
            item = self.queue.get()
            if item is None:
                return
            if self.failed.is_set():
                continue
            stamp, elapsed, data = item
            try:
                missing = round(elapsed * self.rate) - self.frames
                if missing > self.rate * 0.1:
                    while missing > 0:
                        frames = min(missing, self.rate)
                        self.wav.writeframesraw(bytes(frames * self.channels * self.width))
                        self.frames += frames
                        missing -= frames
                self.wav.writeframesraw(data)
                self.frames += len(data) // (self.width * self.channels)
            except Exception as error:
                self.fail(f"could not write {self.path.name}: {error}")
                continue
            if stamp is not None:
                self.emitter.emit("track", track=self.name, captured_at=iso(stamp))

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.queue.put(None, timeout=10)
        except queue.Full:
            pass
        self.thread.join(timeout=30)
        for step in (self.wav.close, self.file.close):
            try:
                step()
            except Exception as error:
                self.fail(f"could not finish {self.path.name}: {error}")


def load_audio():
    try:
        import pyaudiowpatch as audio
    except ImportError as error:
        raise AudioError(
            "PyAudioWPatch is not installed (pip install PyAudioWPatch)"
        ) from error
    return audio


def resolve_devices(pa, audio, microphone=True):
    """(loopback device of the default output, default microphone or None). Opens nothing.

    With ``microphone=False`` the input side is not inspected at all."""
    try:
        api = pa.get_host_api_info_by_type(audio.paWASAPI)
    except (OSError, AttributeError) as error:
        raise AudioError("WASAPI is not available on this machine") from error
    out_index = api.get("defaultOutputDevice", -1)
    if out_index is None or out_index < 0:
        raise AudioError("there is no default audio output device")
    speakers = pa.get_device_info_by_index(out_index)
    if speakers.get("isLoopbackDevice"):
        loopback = speakers
    else:
        loopback = next(
            (
                device
                for device in pa.get_loopback_device_info_generator()
                if speakers["name"] in device["name"]
            ),
            None,
        )
        if loopback is None:
            raise AudioError(
                f"no WASAPI loopback device exists for output device {speakers['name']!r}"
            )
    mic = None
    if microphone:
        in_index = api.get("defaultInputDevice", -1)
        if in_index is None or in_index < 0:
            raise AudioError("there is no default microphone (input device)")
        mic = pa.get_device_info_by_index(in_index)
    for label, device in (("output loopback", loopback), ("microphone", mic)):
        if device is None:
            continue
        if int(device.get("maxInputChannels", 0)) < 1 or float(
            device.get("defaultSampleRate", 0)
        ) <= 0:
            raise AudioError(f"the {label} device {device.get('name')!r} cannot be recorded")
    return loopback, mic


def callback_for(track, audio):
    def handle(data, frame_count, time_info, status):
        if track.feed(data, frame_count, status):
            return (None, audio.paContinue)
        return (None, audio.paAbort)

    return handle


def quietly(step):
    try:
        step()
    except Exception:
        pass


def is_active(stream):
    try:
        return bool(stream.is_active())
    except Exception:
        return False


# ---------------------------------------------------------------- keyframes

class FrameStore:
    """Private, bounded, numbered keyframe files in one flat directory."""

    def __init__(self, folder, max_bytes=FRAME_MAX_BYTES, max_count=FRAME_MAX_COUNT,
                 budget=FRAME_BUDGET_BYTES):
        self.folder = Path(folder)
        self.max_bytes, self.max_count, self.budget = max_bytes, max_count, budget
        self.count = 0
        self.total = 0
        self.last = None
        self.full = False
        self.oversize_warned = False

    def save(self, png, stderr):
        """Store png if it changed. Returns the file name, or None when nothing was kept."""
        if self.full or not png:
            return None
        digest = hashlib.sha256(png).digest()
        if digest == self.last:
            return None
        if len(png) > self.max_bytes:
            if not self.oversize_warned:
                self.oversize_warned = True
                say(stderr, f"warning: a window image exceeds {self.max_bytes} bytes; it was not saved")
            return None
        if self.count >= self.max_count or self.total + len(png) > self.budget:
            self.full = True
            say(stderr, "warning: keyframe storage limit reached; no more frames will be saved")
            return None
        try:
            name = self._write(png)
        except OSError as error:
            self.full = True
            say(stderr, f"warning: keyframes are off for the rest of this session: {error}")
            return None
        self.last = digest
        self.total += len(png)
        return name

    def _write(self, png):
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        for _ in range(100):
            number = self.count + 1
            self.count = number
            name = f"frame-{number:06d}.png"
            final = self.folder / name
            if os.path.lexists(final):
                continue  # never overwrite, never follow: take the next number
            temporary = self.folder / f".{name}.part"
            fd = os.open(temporary, flags, 0o600)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(png)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.link(temporary, final)  # atomic, fails if the name appeared meanwhile
            except FileExistsError:
                continue
            finally:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
            return name
        raise OSError("could not find a free frame number")


# ---------------------------------------------------------------- screen text

def watch_screen(window, platform, emitter, stop, stderr, pid=None, frames=None):
    last = None
    recognized_image = None
    failures = 0
    text_on = True
    interval = getattr(platform, "screen_interval", SCREEN_INTERVAL)
    while not stop.is_set():
        moment = platform.now()
        try:
            if pid is not None and not platform.owns_window(window, pid):
                say(stderr, "warning: selected window closed; screen text stopped")
                return
            png = platform.grab_png(window)
            if pid is not None and not platform.owns_window(window, pid):
                return
            if frames is not None and png:
                name = frames.save(png, stderr)
                if name:
                    emitter.emit("keyframe", file=name, captured_at=iso(moment))
            text = ""
            if png and text_on:
                signature = hashlib.sha256(png).digest()
                if signature != recognized_image:
                    text = platform.ocr(png)
                    recognized_image = signature
            failures = 0
        except Exception as error:
            failures += 1
            say(stderr, f"warning: selected-window text unavailable: {error}")
            if failures >= SCREEN_FAILURE_LIMIT:
                if frames is None:
                    say(stderr, "warning: screen text is off for the rest of this session")
                    return
                say(stderr, "warning: screen text is off for the rest of this session; keyframes continue")
                text_on = False
                failures = 0
        else:
            text = (text or "").strip()[:MAX_TEXT]
            signature = " ".join(text.split())
            if signature and signature != last:
                last = signature
                emitter.emit("screen", text=text, captured_at=iso(moment))
        stop.wait(interval)


def watch_stdin(stdin, stop):
    try:
        stdin.readline()  # any line, or EOF, ends the session
    except (OSError, ValueError):
        pass
    stop.set()


# ---------------------------------------------------------------- record

def supervise(stop, seconds, tracks, streams):
    end = time.monotonic() + seconds
    while not stop.is_set():
        for track in tracks:
            if track.failed.is_set():
                return f"{track.name} audio capture failed: {track.error}"
        for name, stream in streams:
            if not is_active(stream):
                return f"the {name} audio stream stopped unexpectedly"
        remaining = end - time.monotonic()
        if remaining <= 0:
            return None
        stop.wait(min(0.1, remaining))
    return None


def record(args, platform, stdin, emitter, stderr):
    if not platform.owns_window(args.window, args.pid):
        say(stderr, f"error: window {args.window} is not an open window of process {args.pid}")
        return 1
    folder = Path(args.directory)
    with_mic = not getattr(args, "no_microphone", False)
    paths = {"system": folder / SYSTEM_FILE}
    if with_mic:
        paths["microphone"] = folder / MICROPHONE_FILE
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        say(stderr, f"error: cannot use directory {folder}: {error}")
        return 1
    for path in paths.values():
        if path.exists():
            say(stderr, f"error: {path} already exists; choose an empty directory")
            return 1
    frames = None
    if getattr(args, "save_frames", False):
        if folder.is_symlink() or not folder.is_dir():
            say(stderr, f"error: {folder} is not a real directory; keyframes refused")
            return 1
        frames = FrameStore(folder)
    say(stderr, "note: " + (OUTPUT_SCOPE if with_mic else OUTPUT_SCOPE_ONLY))
    if not with_mic:
        say(stderr, "note: microphone excluded; no input device will be opened")

    pa = None
    tracks, streams, created = [], [], []
    screen = None
    started = False
    failure = None
    stop = threading.Event()
    emitter.on_broken = stop.set
    try:
        audio = platform.audio()
        pa = audio.PyAudio()
        loopback, mic = resolve_devices(pa, audio, with_mic)
        width = pa.get_sample_size(audio.paInt16)
        for name, device in (("system", loopback), *((("microphone", mic),) if with_mic else ())):
            track = Track(
                name,
                paths[name],
                int(device["maxInputChannels"]),
                int(device["defaultSampleRate"]),
                width,
                emitter,
                platform.now,
            )
            tracks.append(track)
            created.append(paths[name])
            stream = pa.open(
                format=audio.paInt16,
                channels=track.channels,
                rate=track.rate,
                input=True,
                input_device_index=int(device["index"]),
                frames_per_buffer=FRAMES_PER_BUFFER,
                start=False,
                stream_callback=callback_for(track, audio),
            )
            streams.append((name, stream))
        emitter.emit("ready")
        for _, stream in streams:
            stream.start_stream()
        started = True
        screen = threading.Thread(
            target=watch_screen,
            args=(args.window, platform, emitter, stop, stderr, args.pid, frames),
            daemon=True,
        )
        screen.start()
        threading.Thread(target=watch_stdin, args=(stdin, stop), daemon=True).start()
        failure = supervise(stop, args.seconds, tracks, streams)
    except Exception as error:
        failure = (
            f"capture failed: {error}" if started else f"could not start capture: {error}"
        )
    finally:
        stop.set()
        for _, stream in reversed(streams):
            quietly(stream.stop_stream)
            quietly(stream.close)
        for track in tracks:
            track.close()
        if pa is not None:
            quietly(pa.terminate)
        if screen is not None:
            screen.join(timeout=3)
    if not started:
        for path in created:
            quietly(path.unlink)
    if failure is None:
        for track in tracks:
            if track.error:
                failure = f"{track.name} audio capture failed: {track.error}"
                break
    if failure:
        say(stderr, "error: " + failure)
        return 1
    for track in tracks:
        if track.first is None:
            say(
                stderr,
                f"warning: no {track.name} samples were received"
                + (" (nothing played on the output device?)" if track.name == "system" else ""),
            )
        elif track.glitches:
            say(stderr, f"warning: {track.name} reported {track.glitches} buffer glitches")
    emitter.finish()
    return 0


# ---------------------------------------------------------------- Windows (ctypes)

def png_from_bgra(raw, width, height):
    """Opaque RGB PNG from top-down BGRA bytes (alpha from PrintWindow is unreliable)."""
    if width <= 0 or height <= 0 or len(raw) != width * height * 4:
        raise ValueError("pixel buffer does not match its size")
    body = bytearray()
    stride = width * 4
    for y in range(height):
        row = raw[y * stride : (y + 1) * stride]
        out = bytearray(width * 3)
        out[0::3] = row[2::4]
        out[1::3] = row[1::4]
        out[2::3] = row[0::4]
        body.append(0)
        body += out

    def chunk(tag, data):
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(body), 1))
        + chunk(b"IEND", b"")
    )


def ocr_png(data):
    """Read one PNG through the OCR helper's binary stdin."""
    from . import inputs

    result = inputs.windows_ocr(pixels=data)
    lines = [item["text"].strip() for item in result["spans"] if item["text"].strip()]
    return "\n".join(lines)[:MAX_TEXT]


@functools.lru_cache(maxsize=1)
def _api():
    import ctypes
    from ctypes import wintypes as W

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    try:  # real pixel sizes for GetWindowRect; best effort
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except (AttributeError, OSError):
        pass

    enum_proc = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    for function, args, result in (
        (user32.EnumWindows, [enum_proc, W.LPARAM], W.BOOL),
        (user32.IsWindow, [W.HWND], W.BOOL),
        (user32.IsWindowVisible, [W.HWND], W.BOOL),
        (user32.IsIconic, [W.HWND], W.BOOL),
        (user32.GetWindowTextLengthW, [W.HWND], ctypes.c_int),
        (user32.GetWindowTextW, [W.HWND, W.LPWSTR, ctypes.c_int], ctypes.c_int),
        (user32.GetWindowThreadProcessId, [W.HWND, ctypes.POINTER(W.DWORD)], W.DWORD),
        (user32.GetWindowLongW, [W.HWND, ctypes.c_int], ctypes.c_long),
        (user32.GetWindowRect, [W.HWND, ctypes.POINTER(W.RECT)], W.BOOL),
        (user32.GetWindowDC, [W.HWND], W.HDC),
        (user32.ReleaseDC, [W.HWND, W.HDC], ctypes.c_int),
        (user32.PrintWindow, [W.HWND, W.HDC, W.UINT], W.BOOL),
        (kernel32.OpenProcess, [W.DWORD, W.BOOL, W.DWORD], W.HANDLE),
        (
            kernel32.QueryFullProcessImageNameW,
            [W.HANDLE, W.DWORD, W.LPWSTR, ctypes.POINTER(W.DWORD)],
            W.BOOL,
        ),
        (kernel32.CloseHandle, [W.HANDLE], W.BOOL),
        (kernel32.GetCurrentProcessId, [], W.DWORD),
        (gdi32.CreateCompatibleDC, [W.HDC], W.HDC),
        (gdi32.CreateCompatibleBitmap, [W.HDC, ctypes.c_int, ctypes.c_int], W.HBITMAP),
        (gdi32.SelectObject, [W.HDC, W.HGDIOBJ], W.HGDIOBJ),
        (gdi32.DeleteObject, [W.HGDIOBJ], W.BOOL),
        (gdi32.DeleteDC, [W.HDC], W.BOOL),
        (
            gdi32.GetDIBits,
            [W.HDC, W.HBITMAP, W.UINT, W.UINT, ctypes.c_void_p, ctypes.c_void_p, W.UINT],
            ctypes.c_int,
        ),
        (
            dwmapi.DwmGetWindowAttribute,
            [W.HWND, W.DWORD, ctypes.c_void_p, W.DWORD],
            ctypes.c_long,
        ),
    ):
        function.argtypes, function.restype = args, result

    class BitmapHeader(ctypes.Structure):
        _fields_ = [
            ("biSize", W.DWORD), ("biWidth", W.LONG), ("biHeight", W.LONG),
            ("biPlanes", W.WORD), ("biBitCount", W.WORD), ("biCompression", W.DWORD),
            ("biSizeImage", W.DWORD), ("biXPelsPerMeter", W.LONG),
            ("biYPelsPerMeter", W.LONG), ("biClrUsed", W.DWORD),
            ("biClrImportant", W.DWORD),
        ]

    class BitmapInfo(ctypes.Structure):
        _fields_ = [("header", BitmapHeader), ("colors", W.DWORD * 3)]

    return SimpleNamespace(
        ctypes=ctypes, W=W, user32=user32, kernel32=kernel32, gdi32=gdi32,
        dwmapi=dwmapi, enum_proc=enum_proc, BitmapInfo=BitmapInfo,
    )


def _process_app(api, pid):
    handle = api.kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return "unknown"
    try:
        size = api.W.DWORD(1024)
        buffer = api.ctypes.create_unicode_buffer(size.value)
        if api.kernel32.QueryFullProcessImageNameW(
            handle, 0, buffer, api.ctypes.byref(size)
        ):
            return Path(buffer.value).stem or "unknown"
        return "unknown"
    finally:
        api.kernel32.CloseHandle(handle)


def _describe(api, hwnd, own_pid):
    user32, ctypes = api.user32, api.ctypes
    if not user32.IsWindowVisible(hwnd):
        return None
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return None
    buffer = ctypes.create_unicode_buffer(min(length, 512) + 1)
    user32.GetWindowTextW(hwnd, buffer, len(buffer))
    title = buffer.value.strip()
    if not title:
        return None
    style = user32.GetWindowLongW(hwnd, -20) & 0xFFFFFFFF  # GWL_EXSTYLE
    if style & 0x80 and not style & 0x40000:  # tool window that is not an app window
        return None
    cloaked = ctypes.c_int(0)
    if api.dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4) == 0 and cloaked.value:
        return None
    pid = api.W.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value or pid.value == own_pid:
        return None
    return {
        "window": int(hwnd),
        "pid": int(pid.value),
        "app": _process_app(api, pid.value),
        "title": title,
    }


def enumerate_windows():
    """Visible, titled, top-level windows. Reads window metadata only."""
    api = _api()
    own = api.kernel32.GetCurrentProcessId()
    found = []

    def visit(hwnd, _):
        try:
            item = _describe(api, hwnd, own)
            if item:
                found.append(item)
        except Exception:
            pass  # a window can vanish while we enumerate
        return True

    callback = api.enum_proc(visit)
    if not api.user32.EnumWindows(callback, 0):
        raise OSError("Windows could not enumerate windows")
    return found


def window_owned_by(window, pid):
    api = _api()
    hwnd = api.W.HWND(window)
    if not api.user32.IsWindow(hwnd):
        return False
    owner = api.W.DWORD(0)
    api.user32.GetWindowThreadProcessId(hwnd, api.ctypes.byref(owner))
    return owner.value == pid


def window_png(window):
    """PNG of the one selected window via PrintWindow into a private bitmap, or None."""
    api = _api()
    ctypes, user32, gdi32 = api.ctypes, api.user32, api.gdi32
    hwnd = api.W.HWND(window)
    if not user32.IsWindow(hwnd) or user32.IsIconic(hwnd):
        return None
    rect = api.W.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0 or width * height > MAX_PIXELS:
        return None
    window_dc = user32.GetWindowDC(hwnd)  # this window's DC, not the screen's
    if not window_dc:
        return None
    memory_dc = bitmap = previous = None
    try:
        memory_dc = gdi32.CreateCompatibleDC(window_dc)
        bitmap = gdi32.CreateCompatibleBitmap(window_dc, width, height)
        if not memory_dc or not bitmap:
            return None
        previous = gdi32.SelectObject(memory_dc, bitmap)
        if not user32.PrintWindow(hwnd, memory_dc, 2):  # PW_RENDERFULLCONTENT
            return None
        info = api.BitmapInfo()
        info.header.biSize = ctypes.sizeof(info.header)
        info.header.biWidth = width
        info.header.biHeight = -height  # top-down
        info.header.biPlanes = 1
        info.header.biBitCount = 32
        info.header.biCompression = 0  # BI_RGB
        pixels = ctypes.create_string_buffer(width * height * 4)
        if gdi32.GetDIBits(memory_dc, bitmap, 0, height, pixels, ctypes.byref(info), 0) != height:
            return None
        return png_from_bgra(pixels.raw, width, height)
    finally:
        if previous:
            gdi32.SelectObject(memory_dc, previous)
        if bitmap:
            gdi32.DeleteObject(bitmap)
        if memory_dc:
            gdi32.DeleteDC(memory_dc)
        user32.ReleaseDC(hwnd, window_dc)


class WindowsPlatform:
    screen_interval = SCREEN_INTERVAL

    def __init__(self):
        if sys.platform != "win32":
            raise UnsupportedPlatform("live meeting capture requires Windows")

    @staticmethod
    def now():
        return datetime.now(timezone.utc)

    audio = staticmethod(load_audio)
    list_windows = staticmethod(enumerate_windows)
    owns_window = staticmethod(window_owned_by)
    grab_png = staticmethod(window_png)
    ocr = staticmethod(ocr_png)


# ---------------------------------------------------------------- CLI

def build_parser():
    parser = argparse.ArgumentParser(
        prog="windows_meeting",
        description="Windows live meeting capture. " + OUTPUT_SCOPE,
    )
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list", help="print selectable windows as JSON")
    sub.add_parser("check", help="load the audio backend without opening a device")
    run = sub.add_parser(
        "record",
        help="record system.wav + microphone.wav (unless --no-microphone) and selected-window text; "
        "stop on a stdin line, stdin EOF or after SECONDS",
    )
    run.add_argument("window", type=int, metavar="WINDOW_ID")
    run.add_argument("pid", type=int, metavar="PID")
    run.add_argument("app", metavar="APP")
    run.add_argument("seconds", type=float, metavar="SECONDS")
    run.add_argument("directory", metavar="DIRECTORY")
    run.add_argument(
        "--save-frames", action="store_true",
        help="also keep changed selected-window images as private frame-NNNNNN.png files (off by default)",
    )
    run.add_argument(
        "--no-microphone", action="store_true",
        help="record only the output device and the selected window; never look up or open a microphone",
    )
    return parser


def main(argv=None, *, platform=None, stdin=None, stdout=None, stderr=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exit_request:
        return exit_request.code if isinstance(exit_request.code, int) else 2
    try:
        platform = platform or WindowsPlatform()
    except UnsupportedPlatform as error:
        say(stderr, f"error: {error}")
        return 2
    if args.action == "check":
        try:
            platform.audio()
            return 0
        except AudioError as error:
            say(stderr, str(error))
            return 1
    if args.action == "list":
        try:
            windows = platform.list_windows()
        except Exception as error:
            say(stderr, f"error: could not list windows: {error}")
            return 1
        stdout.write(json.dumps(windows) + "\n")
        stdout.flush()
        return 0
    problem = (
        "WINDOW_ID must be positive" if args.window <= 0
        else "PID must be positive" if args.pid <= 0
        else "APP must not be empty" if not args.app.strip()
        else f"SECONDS must be between 0 and {MAX_SECONDS}" if not 0 < args.seconds <= MAX_SECONDS
        else None
    )
    if problem:
        say(stderr, f"error: {problem}")
        return 2
    return record(args, platform, stdin, Emitter(stdout), stderr)


if __name__ == "__main__":
    code = main()
    try:
        sys.stdout.flush()
    finally:
        os._exit(code)  # the stdin watcher may still be blocked in readline
