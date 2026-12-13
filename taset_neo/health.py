"""Capture health and continuity, recomputed from the original recording logs.

Nothing here is stored separately: the recorder's own event log, diagnostics and
track metadata are re-read each time, so a status always agrees with the files
the user can open. A meeting is only reported complete when the recorder wrote
its end marker without an error and every track delivered samples.
"""

import json
import statistics
from datetime import datetime
from pathlib import Path

from . import activity, meeting
from .chronology import instant

TRACKS = ("system", "microphone")
QUIET_FLOOR_S = 120


def _iso(value):
    try:
        return instant(value)
    except (ValueError, OverflowError):
        return None


def _stamp(epoch):
    return datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds") if epoch else None


def _folders(store):
    try:
        rows = store.db.execute("SELECT source,folder FROM meeting_original").fetchall()
    except Exception:  # table is created on the first meeting index
        return {}
    found = {}
    for row in rows:
        path = Path(store.open("meeting-folder:" + row["source"], row["folder"]))
        found.setdefault(path, []).append(row["source"])
    return found


def _indexed_channels(store, meeting_id):
    channels = []
    for channel in ("screen", *TRACKS):
        ident = store.tag("identity", f"meeting/{meeting_id}/{channel}".encode())
        if store.db.execute("SELECT 1 FROM source WHERE ident=?", (ident,)).fetchone():
            channels.append(channel)
    return channels


def meeting_record(store, folder, sources):
    record = {"kind": "meeting", "folder": str(folder), "sources": sources, "warnings": [],
              "folder_available": folder.is_dir()}
    if not record["folder_available"]:
        record.update(id=sources[0], app="", state="missing", level="problem",
                      warnings=["The original recording folder was moved or removed."])
        return record
    try:
        meta = json.loads((folder / "session.json").read_text(encoding="utf-8"))
        events, interrupted = meeting.read_log(folder)
    except (OSError, ValueError) as error:
        record.update(id=sources[0], app="", state="unreadable", level="problem",
                      warnings=[f"The recording log could not be read: {error}"])
        return record
    finished = next((e for e in events if e.get("type") == "finished"), None)
    ready = next((e for e in events if e.get("type") == "ready"), {})
    times = [t for t in (_iso(e.get("captured_at")) for e in events) if t is not None]
    started = _iso((finished or {}).get("started_at") or ready.get("started_at") or meta.get("started"))
    started = started if started is not None else (min(times) if times else None)
    ended = _iso((finished or {}).get("ended_at"))
    duration = (finished or {}).get("duration_ms")
    if isinstance(duration, (int, float)):
        duration = duration / 1000
    elif started is not None and times:
        duration = max(times) - started
    warnings = record["warnings"]
    if interrupted:
        warnings.append(meeting.INTERRUPTED)
    if finished is None:
        warnings.append("No end-of-recording marker. The recording may be incomplete.")
    elif finished.get("error"):
        warnings.append(f"Capture ended early: {finished['error']}")
    tracks = {}
    declared = (finished or {}).get("tracks") if isinstance((finished or {}).get("tracks"), dict) else {}
    wanted = meeting.tracks(meta)
    for name in wanted:
        info = declared.get(name) or {}
        wav = folder / (name + ".wav")
        size = wav.stat().st_size if wav.is_file() else 0
        tracks[name] = {"samples": info.get("samples", 0), "offset_ms": info.get("offset_ms"),
                        "gap_filled_ms": info.get("gap_filled_ms", 0), "audio_file": size > 44}
        if info.get("gap_filled_ms"):
            warnings.append(f"{name}: {info['gap_filled_ms'] / 1000:.2f} s of missing audio filled with silence")
        if declared:  # the macOS recorder reports per-track samples; Windows reports only the files
            if not info.get("samples"):
                warnings.append(f"{name}: no audio samples")
            elif size <= 44:
                warnings.append(f"{name}: the audio file is missing or empty")
        elif finished is not None and size <= 44:
            warnings.append(f"{name}: no audio samples")
    warnings.extend(w for w in meeting.diagnostic_warnings(folder) if w not in warnings)
    indexed = _indexed_channels(store, meta.get("id", ""))
    for name in wanted:
        if tracks[name]["audio_file"] and name not in indexed:
            warnings.append(f"{name}: audio saved but no speech is searchable (not recognized, deleted, or not indexed yet)")
    screens = [e for e in events if e.get("type") == "screen" and e.get("text")]
    if finished is not None and not finished.get("error") and not interrupted and not warnings:
        state, level = "complete", "ok"
    elif finished is None or interrupted:
        state, level = "incomplete", "problem"
    else:
        state, level = "attention", "attention"
    record.update(id=meta.get("id", sources[0]), app=meta.get("app", ""), started=_stamp(started),
                  started_at=started, ended=_stamp(ended), duration_s=duration, state=state, level=level,
                  tracks=tracks, indexed=indexed, screen_observations=len(screens),
                  frames_saved=bool(meta.get("save_frames")), microphone="microphone" in wanted, reason=(finished or {}).get("reason"))
    return record


def activity_records(store):
    sessions = {}
    revisions = {s["id"]: s["revision"] for s in store.sources()}
    for item in activity.observations(store):
        try:
            ev = store.evidence(f"{item['source']}.{revisions[item['source']]}.1")
        except (ValueError, KeyError):
            continue
        at = _iso(ev.get("captured_at"))
        if at is None:
            continue
        s = sessions.setdefault(item["session"], {"times": [], "apps": set()})
        s["times"].append(at)
        s["apps"].add(item["app"])
    records = []
    for session, data in sessions.items():
        times = sorted(data["times"])
        gaps = [b - a for a, b in zip(times, times[1:])]
        floor = max(QUIET_FLOOR_S, 6 * statistics.median(gaps)) if gaps else QUIET_FLOOR_S
        quiet = [{"from": _stamp(a), "to": _stamp(b), "seconds": round(b - a)}
                 for a, b in zip(times, times[1:]) if b - a > floor]
        records.append({
            "kind": "activity", "id": session, "app": ", ".join(sorted(data["apps"])),
            "started": _stamp(times[0]), "started_at": times[0], "ended": _stamp(times[-1]),
            "duration_s": times[-1] - times[0], "observations": len(times), "state": "saved",
            "level": "ok", "quiet_periods": quiet, "warnings": [],
            "note": "Quiet periods mean no new distinct text was saved: the screen may have been unchanged, or capture was not running."
                    if quiet else "",
        })
    return records


def captures(store, since=None, until=None):
    """Every recorded capture with its health, oldest first. Optional epoch bounds filter by start."""
    records = [meeting_record(store, folder, sources) for folder, sources in _folders(store).items()]
    records += activity_records(store)
    if since is not None or until is not None:
        records = [r for r in records if r.get("started_at") is not None
                   and (since is None or r["started_at"] >= since) and (until is None or r["started_at"] < until)]
    records.sort(key=lambda r: (r.get("started_at") is None, r.get("started_at") or 0))
    levels = [r["level"] for r in records]
    return {
        "captures": records,
        "summary": {"total": len(records), "ok": levels.count("ok"),
                    "attention": levels.count("attention"), "problem": levels.count("problem")},
        "imports": store.setting("capture", "on"),
    }
