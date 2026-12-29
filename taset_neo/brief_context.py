"""Small, cited context for agents: an activity summary and a prefetched block for chat.

Continuous recording writes a reading every few seconds, so a raw timeline is mostly repeats of
the same window. Agents pay for every token and every round trip, so this module rolls readings
up before they leave Taset:

- ``summary`` groups consecutive screen readings of the same app, window and site into one
  stretch (start, end, minutes, one short excerpt and one citation), adds estimated minutes per
  app, and lists the few non-screen items (meetings, notes) in the range. A morning of
  recording becomes a few hundred tokens instead of thousands of rows.
- ``prefetch`` builds the block Taset attaches to the first chat message: the last 30 minutes as
  a summary plus the best few search hits for the question. Most questions ("what was I doing
  five minutes ago?", "what did we decide about X?") can then be answered in one model turn,
  with no tool calls at all.

Both use the same access rules as the memory server (``agent=True`` keeps private sources out)
and both are written to the audit log by their callers.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta

from . import timeline
from .common import words
from .today import GAP_CAP, credits

EXCERPT = 140
_REL = re.compile(r"^\s*(\d+)\s*(s|sec|secs|m|min|mins|minutes?|h|hr|hrs|hours?|d|days?)\s*ago\s*$", re.I)


def parse_when(text, now=None):
    """'now', '15m ago', '3h ago', '2 days ago', 'today', 'yesterday', YYYY-MM-DD or ISO -> epoch."""
    now = time.time() if now is None else now
    value = str(text or "").strip()
    low = value.lower()
    if low in ("", "now"):
        return now
    match = _REL.match(low)
    if match:
        n, unit = int(match.group(1)), match.group(2)[0]
        return now - n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
    local_now = datetime.fromtimestamp(now).astimezone()
    if low in ("today", "yesterday"):
        day = local_now.date() - timedelta(days=1 if low == "yesterday" else 0)
        return datetime.combine(day, datetime.min.time()).astimezone().timestamp()
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(f"cannot read the time {value!r}; use ISO 8601, 'today', 'now' or '15m ago'") from error
    if stamp.tzinfo is None:
        stamp = stamp.astimezone()
    return stamp.timestamp()


def parse_range(since, until, now=None):
    """The same words as ``parse_when`` for a search's since/until, as ISO text ("" stays open). A plain day in
    ``until`` includes that day, so since=until=2026-12-13 means all of the 13th."""
    def text(value, end=False):
        if not str(value or "").strip():
            return ""
        at = datetime.fromtimestamp(parse_when(value, now)).astimezone()
        low = str(value).strip().lower()
        if end and (low in ("today", "yesterday") or re.fullmatch(r"\d{4}-\d{2}-\d{2}", low)):
            at = datetime.combine(at.date() + timedelta(days=1), datetime.min.time()).astimezone()
        elif end and low == "now":
            at += timedelta(seconds=1)
        return at.isoformat()
    return text(since), text(until, end=True)


def _clock(at, other):
    """HH:MM, with the weekday when the two moments fall on different days."""
    a, b = datetime.fromtimestamp(at).astimezone(), datetime.fromtimestamp(other).astimezone()
    return a.strftime("%H:%M" if a.date() == b.date() else "%a %H:%M")


def _short(text, limit=EXCERPT):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def summary(store, start, end, *, agent=True, max_stretches=15, max_other=10, now=None):
    from .activity import app_label

    if end <= start:
        raise ValueError("the end must be after the start")
    now = time.time() if now is None else now
    screen = timeline.readings(store, start, end, agent=agent)
    sessions = timeline.agent_sessions(store, start, end, agent=agent)
    others, truncated = timeline.entries(store, start, end, agent=agent, limit=max_other + 1,
                                         skip_sources={r["source"] for r in screen} | {r["source"] for r in sessions})
    stretches, apps = [], {}
    for r, credit in zip(screen, credits(screen, min(now, end))):
        app = app_label(r["application"]) if r["application"] else "Unknown app"
        apps[app] = apps.get(app, 0) + credit
        last = stretches[-1] if stretches else None
        if last and (last["app"], last["window"], last["site"]) == (app, r["window"], r["site"]) \
                and r["at"] - last["_to"] <= GAP_CAP:
            last["_to"], last["_last"] = r["at"] + credit, r["source"]
            continue
        stretches.append({"app": app, "window": r["window"], "site": r["site"], "_from": r["at"],
                          "_to": r["at"] + credit, "_last": r["source"]})
    shown = stretches[-max_stretches:]
    out = []
    for s in shown:
        citation, text = timeline.reading_text(store, s["_last"], agent=agent)
        row = {"from": datetime.fromtimestamp(s["_from"]).astimezone().strftime("%H:%M"),
               "to": datetime.fromtimestamp(s["_to"]).astimezone().strftime("%H:%M"),
               "minutes": round((s["_to"] - s["_from"]) / 60, 1), "app": s["app"], "window": _short(s["window"], 90),
               "excerpt": _short(text), "citation": citation}
        if s["site"]:
            row["site"] = s["site"]
        out.append(row)
    other = [{"time": e["time"][11:16], "channel": e["channel_label"], "source": _short(e["source"], 60),
              "excerpt": _short(e["excerpt"]), "citation": e["citation"]} for e in others[:max_other]]
    return {
        "from": datetime.fromtimestamp(start).astimezone().isoformat(timespec="minutes"),
        "to": datetime.fromtimestamp(end).astimezone().isoformat(timespec="minutes"),
        "active_minutes_estimate": round(sum(apps.values()) / 60, 1),
        "apps": [{"app": a, "minutes": round(v / 60, 1)} for a, v in sorted(apps.items(), key=lambda x: -x[1])][:8],
        "stretches": out,
        "earlier_stretches_not_shown": len(stretches) - len(shown),
        "other": other,
        "agent_work": [{"from": _clock(w["at"], w["last"]), "to": _clock(w["last"], w["at"]),
                        "agent": w["agent"], "steps": w["steps"], "summary": _short(w["digest"], 400),
                        "citation": w["citation"]} for w in sorted(sessions, key=lambda w: w["last"])[-8:]],
        "readings": len(screen),
        "more_other": len(others) > max_other or truncated,
        "note": ("Minutes are estimates from screen readings. Taset never records its own window, excluded apps "
                 "(password managers, sign-in pages, ones the user chose) or time when recording was off or "
                 "paused, so a gap usually means one of those, often that the user was in Taset itself. "
                 "Cite with the citation in square brackets."),
    }


def render(data):
    """The summary as compact lines for a prompt."""
    lines = [f"Activity {data['from'][11:16]}–{data['to'][11:16]} (about {data['active_minutes_estimate']} active min; "
             "gaps are usually time in Taset itself or in an excluded app):"]
    if data["apps"]:
        lines.append("Apps: " + ", ".join(f"{a['app']} {a['minutes']}m" for a in data["apps"]))
    for s in data["stretches"]:
        where = s["app"] + (f" · {s['window']}" if s["window"] else "") + (f" · {s['site']}" if s.get("site") else "")
        lines.append(f"- {s['from']}–{s['to']} {where}: {s['excerpt']} [{s['citation']}]")
    for o in data["other"]:
        lines.append(f"- {o['time']} {o['channel']} · {o['source']}: {o['excerpt']} [{o['citation']}]")
    for w in data.get("agent_work", []):
        lines.append(f"- {w['from']}–{w['to']} {w['agent']}: {w['summary']} [{w['citation']}]")
    if not data["stretches"] and not data["other"] and not data.get("agent_work"):
        lines.append("- nothing recorded in this range")
    return "\n".join(lines)


def local_time(item):
    """When the evidence happened, in the owner's local time (agents otherwise quote UTC)."""
    stamp = item.get("captured_at") or item.get("recorded_at") or item.get("at")
    if not stamp:
        return None
    try:
        moment = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    local = moment.astimezone()
    return f"{local:%a %d %b %Y %H:%M} {local.tzname() or local.strftime('%z')}"


def trim_around(text, query, max_chars):
    """Cut ``text`` to ``max_chars`` where the most query words appear together, so the hit is visible."""
    if not max_chars or len(text) <= max_chars:
        return text
    lower = text.casefold()
    terms = [w for w in words(query or "") if len(w) >= 4 or any(c.isdigit() for c in w)]
    spots = []
    for w in terms:
        i = lower.find(w)
        while i >= 0 and len(spots) < 400:
            spots.append(i)
            i = lower.find(w, i + 1)
    if not spots:
        return text[: max_chars - 1].rstrip() + "…"
    lead = max_chars // 3

    def covered(pos):
        window = lower[max(0, pos - lead):pos - lead + max_chars]
        return sum(w in window for w in terms)

    best = max(spots, key=lambda pos: (covered(pos), -pos))
    start = min(max(0, best - lead), len(text) - max_chars + 1)
    piece = text[start:start + max_chars - 2].strip()
    return ("…" if start else "") + piece + ("…" if start + max_chars - 2 < len(text) else "")


def compact_items(items, max_chars=400, query=""):
    """Search hits without index bookkeeping, trimmed around the words that matched, with local time."""
    out = []
    for item in items:
        text = trim_around(" ".join(str(item.get("text", "")).split()), query, max_chars)
        row = {k: item[k] for k in ("citation", "source", "channel", "locator") if item.get(k)}
        when = local_time(item)
        if when:
            row["local_time"] = when
        row["text"] = text
        out.append(row)
    return out


def prefetch(store, question, *, agent=True, now=None, minutes=30, hits=4):
    """The context block for a chat's first message, and what it read (for the audit log)."""
    now = time.time() if now is None else now
    recent = summary(store, now - minutes * 60, now + 1, agent=agent, max_stretches=8, max_other=5, now=now)
    try:
        found = store.search(question, hits, agent=agent, learn=False).get("items", [])
    except Exception:
        found = []
    found = compact_items(found, 300, question)
    parts = [render(recent)]
    if found:
        parts.append("Search hits for the question:")
        parts += [f"- {f.get('source', '')}: {f['text']} [{f['citation']}]" for f in found]
    block = ("Context Taset attached from the user's memory (cite what you use; call the memory tools only "
             "if this is not enough):\n" + "\n".join(parts))
    cited = [s["citation"] for s in recent["stretches"]] + [o["citation"] for o in recent["other"]] + \
            [f["citation"] for f in found]
    return block, {"items": [{"citation": c} for c in cited]}
