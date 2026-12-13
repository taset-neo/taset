"""One day at a glance: what was recorded, where time went, meetings, decisions and what waits.

Counts are readings, not lines: one reading is one look at the window in front, however many
paragraphs it held. Time per app is an estimate from the gaps between readings (each gap capped),
and the page says so. Everything else is counted from stored evidence.
"""

from __future__ import annotations

from datetime import date, datetime

from . import recap, timeline

GAP_CAP = 300  # seconds credited to one reading at most (idle time is not work time)
MIN_CREDIT = 10


def _app(name):
    from .activity import app_label
    return app_label(name)


def credits(readings, now=None):
    """Seconds credited to each reading: the gap to the next one, capped (idle time is not work time)."""
    out = []
    for i, r in enumerate(readings):
        nxt = readings[i + 1]["at"] if i + 1 < len(readings) else (now if now else r["at"] + MIN_CREDIT)
        out.append(max(MIN_CREDIT, min(GAP_CAP, nxt - r["at"])))
    return out


def time_by_app(readings, now=None):
    """Seconds per app from consecutive screen readings (``timeline.readings``), oldest first."""
    totals = {}
    for r, gap in zip(readings, credits(readings, now)):
        if r.get("application"):
            app = _app(r["application"])
            totals[app] = totals.get(app, 0) + gap
    return sorted(({"app": a, "seconds": round(s)} for a, s in totals.items()), key=lambda r: -r["seconds"])


def sites(readings, limit=6):
    counts = {}
    for r in readings:
        if r.get("site"):
            counts[r["site"]] = counts.get(r["site"], 0) + 1
    return [{"site": h, "readings": n} for h, n in sorted(counts.items(), key=lambda x: -x[1])[:limit]]


def summary(store, day=None, now=None, runs=None, suggestions=None):
    import time as _time
    day = day or date.today().isoformat()
    start, end = timeline.day_bounds(day)
    screen = timeline.readings(store, start, end)
    other, _ = timeline.entries(store, start, end, limit=timeline.MAX_SCAN, skip_sources={r["source"] for r in screen})
    current = now if now is not None else (_time.time() if start <= _time.time() < end else None)
    apps = time_by_app(screen, current)
    channels = {"screen": len(screen)} if screen else {}
    for e in other:
        channels[e["channel"]] = channels.get(e["channel"], 0) + 1
    moments = [r["at"] for r in screen] + [e["at"] for e in other]
    clock = lambda at: datetime.fromtimestamp(at).astimezone().isoformat(timespec="seconds")  # noqa: E731
    rec = recap.recap(store, day)
    reads = store.db.execute("SELECT count(*) FROM agent_access WHERE at >= ? AND at < ?", (start, end)).fetchone()[0]
    sources = store.sources()
    return {
        "day": day,
        "readings": len(screen) + len(other),
        "screen_readings": len(screen),
        "channels": channels,
        "first": clock(min(moments)) if moments else None,
        "last": clock(max(moments)) if moments else None,
        "apps": apps[:8],
        "tracked_seconds": sum(a["seconds"] for a in apps),
        "sites": sites(screen),
        "meetings": [{"app": _app(m["app"]) or "Meeting", "first": m["first"], "last": m["last"],
                      "minutes": max(1, round((m["last"] - m["first"]) / 60))} for m in timeline.meetings(other)],
        "recap": [{"title": s["title"], "items": s["items"][:4], "more": max(0, len(s["items"]) - 4)}
                  for s in rec.get("sections", [])],
        "recap_status": rec.get("status"),
        "agent_reads": reads,
        "waiting": (runs or 0) + (suggestions or 0),
        "sources": {"total": len(sources), "shared": sum(1 for s in sources if s.get("agent"))},
        "undated": timeline.undated_sources(store),
    }


def duration(seconds):
    if 0 < seconds < 30:
        return "under 1 min"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60:02d} min"
