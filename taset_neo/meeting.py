"""Explicit meeting recording, channel-specific evidence and recoverable local originals."""
import re
import json
import os
import subprocess
import tempfile
import shutil
import sys
import time
import wave
from array import array
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from .filesystem import private_directory
from .inputs import chunks, macos_media
from .mac_helpers import command


MICROPHONE_OFF = "Microphone: off. The microphone is never opened, asked for or saved."


def tracks(meta):
    """Audio tracks a session was meant to record. Sessions from before this choice existed had both."""
    return ("system",) if meta.get("microphone") is False else ("microphone", "system")


def backend():
    if sys.platform == "darwin":
        return command("meeting")
    if sys.platform == "win32":
        if getattr(sys, "frozen", False):
            return [str(Path(sys.executable).with_name("taset-cli.exe")), "_meeting-backend"]
        return [sys.executable, "-m", "taset_neo.windows_meeting"]
    raise ValueError("live meetings require macOS or Windows")


def windows():
    result = subprocess.run([*backend(), "list"], capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise ValueError(result.stderr.strip()[-600:] or "Window listing failed")
    return json.loads(result.stdout)


def record(store, choice, seconds, parent, stopping=lambda: False, status=lambda message: None, *, save_frames=False,
           microphone=True):
    if not 1 <= seconds <= 7200:
        raise ValueError("choose a duration from one second to two hours")
    if store.setting("capture", "on") != "on":
        raise ValueError("workspace capture is paused")
    folder = Path(parent).expanduser().resolve(strict=True) / ("Taset meeting " + uuid4().hex)
    private_directory(folder)
    cmd = [*backend(), "record", str(choice["window"]), str(choice["pid"]),
           choice["app"], str(seconds), str(folder)]
    if save_frames:
        cmd.append("--save-frames")
    if not microphone:
        cmd.append("--no-microphone")
    metadata = {"format": 1, "id": uuid4().hex, "app": choice["app"],
                "save_frames": save_frames, "microphone": bool(microphone), "started": datetime.now(timezone.utc).isoformat()}
    (folder / "session.json").write_text(json.dumps(metadata), encoding="utf-8")
    status(f"Starting capture{'' if microphone else ' (microphone off)'}. Local recordings: {folder}")
    with (folder / "events.jsonl").open("xb") as events, (folder / "diagnostics.txt").open("xb") as errors:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=events, stderr=errors)
        deadline = time.monotonic() + seconds + 45
        ready = False
        try:
            while proc.poll() is None:
                if not ready and (folder / "events.jsonl").stat().st_size:
                    with (folder / "events.jsonl").open("rb") as log:
                        first = log.readline(8192)
                    if first.endswith(b"\n") and json.loads(first).get("type") == "ready":
                        ready = True
                        status(f"Recording the meeting{' (microphone off)' if not microphone else ''}. Return here to stop. Local files: {folder}")
                if stopping() or store.setting("capture", "on") != "on" or time.monotonic() >= deadline:
                    break
                time.sleep(0.2)
        except KeyboardInterrupt:
            pass
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    if proc.returncode:
        detail = (folder / "diagnostics.txt").read_text(encoding="utf-8", errors="replace")[-600:]
        raise ValueError(f"Recording interrupted. Local files: {folder}. {detail}")
    if store.setting("capture", "on") != "on":
        return {"directory": str(folder), "status": "paused; recording stopped; indexing deferred"}
    status("Recording stopped. Indexing local evidence…")
    return index(store, folder)


def whisper_input(path, temporary):
    """Keep native-rate originals. whisper.cpp accepts mono 16 kHz PCM."""
    with wave.open(str(path), "rb") as source:
        rate, channels = source.getframerate(), source.getnchannels()
        if source.getsampwidth() != 2:
            raise ValueError("expected a 16-bit meeting track")
        if rate == 16000 and channels == 1:
            return path
        import audioop
        output = temporary / "speech.wav"
        state = None
        with wave.open(str(output), "wb") as target:
            target.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            while data := source.readframes(8192):
                if channels == 2:
                    data = audioop.tomono(data, 2, 0.5, 0.5)
                elif channels > 2:
                    samples = array("h", data)
                    data = array("h", (sum(samples[i:i + channels]) // channels
                                       for i in range(0, len(samples), channels))).tobytes()
                mono, state = audioop.ratecv(data, 2, 1, rate, 16000, state)
                target.writeframesraw(mono)
        return output


def local_speech(path):
    model = os.environ.get("TASET_WHISPER_MODEL")
    if not model:
        if sys.platform == "darwin":
            return macos_media(path)
        raise ValueError("WAV saved; set TASET_WHISPER_MODEL to a local whisper.cpp model and install whisper-cli to index speech")
    exe = shutil.which("whisper-cli")
    if not exe or not Path(model).is_file():
        raise ValueError("whisper-cli and the configured local model must both exist")
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "transcript"
        audio = whisper_input(path, Path(tmp))
        result = subprocess.run([exe, "-m", model, "-f", str(audio), "-oj", "-of", str(target)],
                                capture_output=True, timeout=7200)
        if result.returncode:
            raise ValueError("local whisper.cpp transcription failed: " + result.stderr.decode(errors="replace")[-300:])
        segments = json.loads(target.with_suffix(".json").read_text(encoding="utf-8"))["transcription"]
        return {"spans": [{"text": x["text"], "start_ms": x["offsets"]["from"],
                           "end_ms": x["offsets"]["to"]} for x in segments]}


INTERRUPTED = "The final event was interrupted. Earlier evidence was recovered."


def read_log(folder):
    """Parsed recorder events and whether the final line was cut off mid-write."""
    events = []
    with (Path(folder) / "events.jsonl").open(encoding="utf-8") as log:
        for line in log:
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                if line.endswith("\n"):
                    raise
                return events, True
    return events, False


def diagnostic_warnings(folder):
    path = Path(folder) / "diagnostics.txt"
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", errors="replace") as log:
        return [line.strip() for line in log if line.startswith("warning:")]


def index(store, directory, transcribe=None):
    folder = Path(directory).expanduser().resolve(strict=True)
    if store.setting("capture", "on") != "on":
        raise ValueError("workspace capture is paused")
    meta = json.loads((folder / "session.json").read_text(encoding="utf-8"))
    if meta.get("format") != 1 or not isinstance(meta.get("id"), str):
        raise ValueError("invalid meeting directory")
    spans, origins, problems = [], {}, []
    finished = False
    pictures = {}
    events, interrupted = read_log(folder)
    if interrupted:
        problems.append(INTERRUPTED)
    for event in events:
        channel = event.get("type")
        at = event.get("captured_at")
        if channel == "keyframe" and at and meta.get("save_frames") is True:
            name = event.get("file", "")
            if valid_frame(name) and (folder / name).is_file() and not (folder / name).is_symlink():
                pictures[at] = name
        elif channel == "screen" and at and event.get("text"):
            for part in chunks(event["text"], f"{at} · screen"):
                spans.append({**part, "captured_at": at, "channel": "screen",
                              **({"frame": pictures[at]} if at in pictures else {})})
        elif channel == "finished":
            finished = True
            if not isinstance(event.get("tracks"), dict):
                continue
            start = datetime.fromisoformat(event["started_at"].replace("Z", "+00:00"))
            for track, info in event["tracks"].items():
                gap = info.get("gap_filled_ms", 0)
                if gap:
                    problems.append(f"{track}: {gap / 1000:.2f} s of missing audio filled with silence")
                if info.get("samples"):
                    origins[track] = (start + timedelta(milliseconds=info["offset_ms"])).isoformat()
            if event.get("error"):
                problems.append(f"Capture ended early: {event['error']}")
        elif channel == "track" and at:
            origins[event["track"]] = at
    if not finished:
        problems.append("No end-of-recording marker. The recording may be incomplete.")
    for line in diagnostic_warnings(folder):
        if line not in problems:
            problems.append(line)
    sources = []
    def link_original(source):
        store.db.execute("""CREATE TABLE IF NOT EXISTS meeting_original(
            source TEXT PRIMARY KEY REFERENCES source(id) ON DELETE CASCADE, folder BLOB NOT NULL)""")
        store.db.execute("INSERT OR REPLACE INTO meeting_original VALUES(?,?)",
                         (source, store.seal("meeting-folder:" + source, str(folder))))

    def save(channel, evidence):
        if not evidence:
            return
        identity = f"meeting/{meta['id']}/{channel}"
        with store.tx():
            ident = store.tag("identity", identity.encode())
            if store.db.execute("SELECT 1 FROM erased WHERE ident=?", (ident,)).fetchone():
                problems.append(f"{channel}: previously deleted from memory")
                return
            prior = store.db.execute("SELECT id FROM source WHERE ident=?", (ident,)).fetchone()
            if prior:
                link_original(prior[0])
                sources.append(prior[0])
                return
            for entry in evidence:
                entry["meeting_id"] = meta["id"]
            r = store.ingest(f"{meta['app']} meeting · {channel}", evidence, identity, False, "meeting")
            link_original(r["source"])
            sources.append(r["source"])
    matched = {s.get("frame") for s in spans}
    for at, name in pictures.items():
        if name not in matched:
            spans.append({"text": f"Window image from {meta['app']}", "locator": f"{at} · window image",
                          "captured_at": at, "channel": "screen", "frame": name})
    save("screen", spans)
    for track in tracks(meta):
        path = folder / (track + ".wav")
        if not path.is_file() or path.stat().st_size <= 44:
            problems.append(f"{track}: no audio samples")
            continue
        try:
            speech = (transcribe or local_speech)(path)["spans"]
            evidence = []
            for seg in speech:
                ms = int(seg.get("start_ms") or 0)
                for part in chunks(seg["text"], f"{track} +{ms} ms"):
                    entry = {**part, "channel": track, "start_ms": ms, "end_ms": seg.get("end_ms")}
                    if track in origins:
                        entry["captured_at"] = (datetime.fromisoformat(origins[track].replace("Z", "+00:00"))
                                                + timedelta(milliseconds=ms)).isoformat()
                    evidence.append(entry)
            save(track, evidence)
            if not evidence:
                problems.append(f"{track}: no speech recognized")
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            problems.append(f"{track}: {exc}")
    return {"directory": str(folder), "sources": sources, "warnings": problems}


def valid_frame(name):
    return isinstance(name, str) and re.fullmatch(r"frame-[0-9]{6}\.(jpg|png)", name) is not None


def original_image(store, citation):
    name = store.evidence(citation).get("frame")
    if not valid_frame(name):
        raise ValueError("this excerpt has no linked image")
    path = original_folder(store, citation) / name
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("the original image is missing or has changed")
    return path


def original_folder(store, citation):
    evidence = store.evidence(citation)
    if evidence.get("kind") != "meeting":
        raise ValueError("select a meeting citation")
    source = citation.split(".")[0]
    row = store.db.execute("SELECT folder FROM meeting_original WHERE source=?", (source,)).fetchone()
    if row is None:
        raise ValueError("no linked original for this citation")
    folder = Path(store.open("meeting-folder:" + source, row[0]))
    if not folder.is_dir():
        raise ValueError("the original recording folder was moved or removed")
    return folder


def register(sub):
    cmd = sub.add_parser("meeting").add_subparsers(dest="operation", required=True)
    cmd.add_parser("windows")
    cmd.add_parser("index").add_argument("directory")
    start = cmd.add_parser("record")
    start.add_argument("window", type=int)
    start.add_argument("directory", help="existing folder for private local recording files")
    start.add_argument("--save-frames", action="store_true", help="keep images of the selected window in the recording folder")
    start.add_argument("--no-microphone", action="store_true",
                       help="record only the meeting output and the selected window; never open the microphone")
    start.add_argument("--seconds", type=int, default=1800)


def dispatch(store, args):
    if args.operation == "index":
        return index(store, args.directory)
    choices = windows()
    if args.operation == "windows":
        return choices
    choice = next((w for w in choices if w["window"] == args.window), None)
    if not choice:
        raise ValueError("selected window is unavailable")
    if not sys.stdin.isatty():
        raise ValueError("recording requires interactive confirmation")
    if args.save_frames:
        print("Selected-window images will be kept in the recording folder.", file=sys.stderr)
    heard = "output audio only. " + MICROPHONE_OFF if args.no_microphone else "your microphone and output audio"
    print(f"Record {choice['title']}, {heard} for up to {args.seconds}s? "
          "Local files remain in the selected folder. Windows captures device-wide output. "
          "Confirm everyone has agreed. Type RECORD:", file=sys.stderr)
    if input().strip() != "RECORD":
        return {"status": "cancelled"}
    return record(store, choice, args.seconds, args.directory, status=lambda s: print(s, file=sys.stderr), save_frames=args.save_frames,
                  microphone=not args.no_microphone)
