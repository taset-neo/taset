"""Chronological evidence by source-reported time, with exact citations.

Everything here reads the same encrypted spans and ``event_time`` index that
search uses, so a timeline row opens to precisely the excerpt a search result
would. Nothing is inferred: rows without a recorded time are never placed on a
day, and the owner is told how many sources were left out.
"""

import re
import time
from datetime import date, datetime, timedelta

from .chronology import instant

CHANNELS = {
    "screen": "Screen",
    "microphone": "Your microphone",
    "system": "Meeting output",
    "agent": "Agent work",
}
MAX_SCAN = 5000
_YEAR_ONE = 62135596800  # seconds from year 1 to 1970, so earlier times are not rounded the wrong way
ROW_CAP = 500_000  # index rows looked at for one range; only the rows kept are decrypted
EXCERPT = 300
_MEETING_NAME = re.compile(r"^(?P<app>.*) meeting · (?:screen|microphone|system)$")


def channel_label(channel):
    return CHANNELS.get(channel, str(channel).capitalize() if channel else "Other")


def _local(at, tz):
    stamp = datetime.fromtimestamp(at, tz) if tz else datetime.fromtimestamp(at).astimezone()
    return stamp


def _midnight(day, tz):
    start = datetime.combine(day, datetime.min.time())
    return start.replace(tzinfo=tz) if tz else start.astimezone()


def day_bounds(day, tz=None):
    """Epoch [start, end) of one calendar day in ``tz`` (the system zone by default)."""
    try:
        parsed = date.fromisoformat(day)
    except (TypeError, ValueError):
        raise ValueError("day must be YYYY-MM-DD") from None
    return (
        _midnight(parsed, tz).timestamp(),
        _midnight(parsed + timedelta(days=1), tz).timestamp(),
    )


def _rows(store, start, end, agent, limit):
    return store.db.execute(
        """SELECT p.id,p.source,e.at FROM event_time e JOIN span p ON p.id=e.span
        JOIN source s ON s.id=p.source LEFT JOIN applicability a ON a.span=p.id
        WHERE e.at>=? AND e.at<? AND (?=0 OR s.agent=1)
        AND (a.task IS NULL OR a.task=?) AND (a.expires IS NULL OR a.expires>?)
        ORDER BY e.at,p.source,p.pos LIMIT ?""",
        (start, end, int(agent), store.tag("task", b""), time.time(), limit),
    ).fetchall()


def _entry(ev, at, tz, full=False):
    channel = ev.get("channel") or ev.get("kind") or "text"
    app = ev.get("application")
    named = _MEETING_NAME.match(ev.get("source", ""))
    if not app and named:
        app = named.group("app")
    text = ev.get("text", "")
    return {
        "citation": ev["citation"],
        "at": at,
        "time": _local(at, tz).isoformat(timespec="seconds"),
        "channel": channel,
        "channel_label": channel_label(channel),
        "source": ev.get("source", ""),
        "kind": ev.get("kind", ""),
        "revision": ev.get("revision"),
        "locator": ev.get("locator", ""),
        "application": app or "",
        "meeting_id": ev.get("meeting_id", ""),
        "start_ms": ev.get("start_ms"),
        "excerpt": text if len(text) <= EXCERPT else text[: EXCERPT - 1].rstrip() + "…",
        "has_frame": bool(ev.get("frame")),
        "corrected": bool(ev.get("corrected")),
        **({"text": text} if full else {}),
    }


def entries(store, since, until, *, agent=False, channels=None, tz=None, limit=500, full=False, skip_sources=()):
    """Dated evidence in [since, until) epoch seconds, oldest first.

    ``skip_sources`` leaves whole sources out before anything is decrypted; callers pass the screen
    readings (see ``readings``) so a day of continuous recording does not crowd out meetings and notes.
    """
    if not 1 <= limit <= MAX_SCAN or since >= until:
        raise ValueError("choose a valid time range and limit")
    skip = set(skip_sources)
    found, truncated = [], False
    with store.tx(read_only=True):
        rows = _rows(store, since, until, agent, ROW_CAP + 1)
        if len(rows) > ROW_CAP:
            truncated, rows = True, rows[:ROW_CAP]
        for row in rows:
            if row["source"] in skip:
                continue
            if len(found) == limit:
                truncated = True
                break
            try:
                ev = store.evidence(row["id"], agent)
            except ValueError:  # retired between the index read and the open
                continue
            item = _entry(ev, row["at"], tz, full)
            if channels and item["channel"] not in channels:
                continue
            found.append(item)
    return found, truncated


def readings(store, since, until, *, agent=False):
    """Screen readings in [since, until), one row per reading of a window, oldest first.

    Recording saves each reading as its own source with one excerpt per paragraph, so a day holds
    thousands of readings and tens of thousands of excerpts. This groups the time index by source and
    opens one excerpt per reading (for its app, window and site), so whole days stay fast and are never
    cut off. ``reading_text`` opens the rest of one reading when its words are needed.
    """
    out = []
    with store.tx(read_only=True):
        for row in _by_source(store, since, until, agent):
            if store.open(row["sid"], row["meta"]).get("kind") != "window":
                continue
            first = store.db.execute("SELECT id FROM span WHERE source=? AND pos=?", (row["sid"], row["pos"])).fetchone()
            try:
                ev = store.evidence(first["id"], agent)
            except ValueError:
                continue
            from .activity import site_of
            out.append({"source": row["sid"], "at": row["at"], "excerpts": row["n"], "citation": first["id"],
                        "application": ev.get("application", ""), "window": ev.get("window_title", ""),
                        "site": site_of(ev.get("url") or ""), "evidence": ev})
    return out


def _by_source(store, since, until, agent):
    """The time index in [since, until) grouped by source: first and last time, excerpt count."""
    return store.db.execute(
        """SELECT p.source sid, s.metadata meta, min(e.at) at, max(e.at) last, count(*) n, min(p.pos) pos
        FROM event_time e JOIN span p ON p.id=e.span JOIN source s ON s.id=p.source
        LEFT JOIN applicability a ON a.span=p.id
        WHERE e.at>=? AND e.at<? AND (?=0 OR s.agent=1)
        AND (a.task IS NULL OR a.task=?) AND (a.expires IS NULL OR a.expires>?)
        GROUP BY p.source ORDER BY at""",
        (since, until, int(agent), store.tag("task", b""), time.time()),
    ).fetchall()


def agent_sessions(store, since, until, *, agent=False):
    """Coding-agent sessions with steps in [since, until), one row each with its digest (see agent_traces)."""
    from .agent_traces import SOURCE_PREFIX
    out = []
    with store.tx(read_only=True):
        for row in _by_source(store, since, until, agent):
            meta = store.open(row["sid"], row["meta"])
            if meta.get("kind") != "session" or not str(meta.get("name", "")).startswith(SOURCE_PREFIX):
                continue
            first = store.db.execute("SELECT id FROM span WHERE source=? AND pos=0", (row["sid"],)).fetchone()
            try:
                ev = store.evidence(first["id"], agent)
            except (ValueError, TypeError):
                continue
            out.append({"source": row["sid"], "at": row["at"], "last": row["last"], "steps": row["n"],
                        "agent": ev.get("application", ""), "project": ev.get("project", ""),
                        "digest": ev.get("text", ""), "citation": first["id"], "evidence": ev})
    return out


def reading_text(store, source, *, agent=False):
    """The longest excerpt of one reading (usually the content, not a heading): (citation, text)."""
    best = (None, "")
    for row in store.db.execute("SELECT id FROM span WHERE source=? ORDER BY pos", (source,)):
        try:
            text = store.evidence(row["id"], agent).get("text", "")
        except ValueError:
            continue
        if len(text) > len(best[1]):
            best = (row["id"], text)
    return best


def days(store, *, agent=False, tz=None):
    """Calendar days with dated evidence, newest first."""
    # Counted by the database in quarter hours (every time zone's midnight falls on one) from the time index
    # alone, then what this reader may not see is taken off: usually little or nothing, so this stays fast.
    bucket = f"CAST((at+{_YEAR_ONE})/900 AS INTEGER)"
    with store.tx(read_only=True):
        blocks = dict(store.db.execute(f"SELECT {bucket}, count(*) FROM event_time GROUP BY 1").fetchall())
        hidden = store.db.execute(
            f"""SELECT {bucket}, count(*) FROM event_time WHERE span IN (
              SELECT span FROM applicability WHERE task IS NOT NULL AND task!=? OR expires IS NOT NULL AND expires<=?
              UNION SELECT p.id FROM source s JOIN span p ON p.source=s.id WHERE ?=1 AND s.agent=0) GROUP BY 1""",
            (store.tag("task", b""), time.time(), int(agent))).fetchall()
    for block, n in hidden:
        blocks[block] -= n
    counts = {}
    for block, n in blocks.items():
        if n:
            key = _local(block * 900 - _YEAR_ONE, tz).date().isoformat()
            counts[key] = counts.get(key, 0) + n
    return [{"day": d, "events": counts[d]} for d in sorted(counts, reverse=True)]


def undated_sources(store):
    """Sources with no span carrying a recorded time (they never appear on a day)."""
    return store.db.execute(
        """SELECT count(*) FROM source s WHERE NOT EXISTS
        (SELECT 1 FROM span p JOIN event_time e ON e.span=p.id WHERE p.source=s.id)"""
    ).fetchone()[0]


def meetings(items):
    grouped = {}
    for item in items:
        if not item["meeting_id"]:
            continue
        m = grouped.setdefault(
            item["meeting_id"],
            {"meeting_id": item["meeting_id"], "app": item["application"],
             "first": item["at"], "last": item["at"], "channels": {}},
        )
        m["first"], m["last"] = min(m["first"], item["at"]), max(m["last"], item["at"])
        m["channels"][item["channel"]] = m["channels"].get(item["channel"], 0) + 1
    return sorted(grouped.values(), key=lambda m: m["first"])


def day(store, day, *, agent=False, channels=None, tz=None, limit=500):
    """One day, oldest first: one row per screen reading (not per line) plus every other dated excerpt."""
    start, end = day_bounds(day, tz)
    every = readings(store, start, end, agent=agent)
    sessions = agent_sessions(store, start, end, agent=agent)
    screen = every if not channels or "screen" in channels else []
    work = sessions if not channels or "agent" in channels else []
    rest = set(channels or ()) - {"screen", "agent"}
    others, truncated = ([], False) if channels and not rest else entries(
        store, start, end, agent=agent, channels=rest or None, tz=tz, limit=limit,
        skip_sources={r["source"] for r in every} | {r["source"] for r in sessions})
    rows = sorted([{**_entry(r["evidence"], r["at"], tz), "excerpts": r["excerpts"], "window": r["window"],
                    "site": r["site"]} for r in screen]
                  + [{**_entry(r["evidence"], r["at"], tz), "steps": r["steps"]} for r in work] + others,
                  key=lambda e: e["at"])
    if len(rows) > limit:
        rows, truncated = rows[:limit], True
    counts = {}
    for item in rows:
        counts[item["channel"]] = counts.get(item["channel"], 0) + 1
    return {
        "day": day,
        "utc_offset": _local(start, tz).strftime("%z"),
        "events": rows,
        "channels": counts,
        "meetings": meetings(rows),
        "first": rows[0]["time"] if rows else None,
        "last": rows[-1]["time"] if rows else None,
        "truncated": truncated,
        "undated_sources": 0 if agent else undated_sources(store),
    }


def around(store, citation, seconds=90, *, agent=False, tz=None, limit=40):
    """What else was recorded within ``seconds`` of one excerpt, same meeting or source."""
    if not 1 <= seconds <= 900:
        raise ValueError("choose 1–900 seconds")
    ev = store.evidence(citation, agent)
    try:
        at = instant(ev.get("recorded_at") or ev.get("captured_at"))
    except (ValueError, OverflowError):
        at = None
    if at is None:
        raise ValueError("this excerpt has no recorded time")
    # The recorded time is the event time; the citation row's index value may carry
    # sub-second precision, so widen by a second and filter back exactly.
    items, _ = entries(store, at - seconds, at + seconds + 1e-6, agent=agent, tz=tz, limit=MAX_SCAN)
    meeting = ev.get("meeting_id")
    source = citation.split(".")[0]
    related = [
        {**i, "offset_s": round(i["at"] - at, 2), "current": i["citation"] == citation}
        for i in items
        if (meeting and i["meeting_id"] == meeting) or (not meeting and i["citation"].split(".")[0] == source)
    ]
    related.sort(key=lambda i: (abs(i["offset_s"]), i["at"]))
    related = related[:limit]
    related.sort(key=lambda i: i["at"])
    return {"citation": citation, "at": at, "seconds": seconds, "events": related}
