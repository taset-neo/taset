"""Usage signals a test user can send to the Taset team: what happened, never what it was about.

The file holds counts, timings and outcomes only: readings per day and channel, which public
apps were used (anything not on a fixed public list is "other app"), whether recommendations
were shown, withheld, prepared, approved or dismissed, how chats went (turns, tool calls,
permission answers, verified citations) and how agents read memory. It never holds text,
window titles, page addresses, search terms, citations, source names or file paths.
Identifiers are keyed hashes that only link one export to the next from the same workspace.

Export is two steps, like traces: ``preview`` shows the exact file and its digest; ``export``
writes it only if the digest still matches what the person read. Nothing is sent anywhere;
the person decides whether to send the file.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import date, datetime, timedelta

from .common import canonical

SCHEMA = "taset.signals"
VERSION = 1
MAX_DAYS = 60


def _id(store, kind, value):
    return store.tag("signals-" + kind, str(value).encode())[:16]


def _public_app(bundle):
    from .activity import APP_NAMES
    return APP_NAMES.get(str(bundle).casefold(), "other app")


def _version():
    from . import __version__
    return __version__


def build(store, days=14, today=None):
    if not 1 <= days <= MAX_DAYS:
        raise ValueError(f"choose 1 to {MAX_DAYS} days")
    from . import acp, automations, recorder, timeline, workflows

    today = today or date.today()
    start = datetime.combine(today - timedelta(days=days - 1), datetime.min.time()).astimezone().timestamp()
    per_day = {}
    for offset in range(days):
        day = (today - timedelta(days=days - 1 - offset)).isoformat()
        lo, hi = timeline.day_bounds(day)
        screen = timeline.readings(store, lo, hi)
        rows = screen + timeline.entries(store, lo, hi, limit=timeline.MAX_SCAN,
                                         skip_sources={r["source"] for r in screen})[0]
        channels, apps = {}, {}
        for e in rows:
            e.setdefault("channel", "screen")
            channels[e["channel"]] = channels.get(e["channel"], 0) + 1
            if e.get("application"):
                name = _public_app(e["application"])
                apps[name] = apps.get(name, 0) + 1
        per_day[day] = {"readings": len(rows), "channels": channels, "apps": apps}

    rec_cfg = recorder.settings(store)
    recommendations = []
    for r in workflows.suggestions(store, include_withheld=True):
        fb = automations.feedback(store, r["family"])
        recommendations.append({
            "id": _id(store, "family", r["family"]), "kind": r["kind"], "observed_days": r["observed_days"],
            "shown": r["review"]["shown"], "strength": r["review"].get("strength"),
            "withheld_because": _reason(r["review"].get("withheld_because")),
            "prepared": fb["prepared"], "approved": fb["approved"], "dismissed": fb["dismissed"],
        })
    runs = dict(store.db.execute("SELECT state,count(*) FROM run WHERE created >= ? GROUP BY state", (start,)))

    chats = []
    for c in acp.chats(store, 500):
        if c["updated"] < start:
            continue
        kinds = {}
        choices = {"allowed": 0, "rejected": 0, "cancelled": 0}
        memory_tools = other_tools = 0
        for e in c["events"]:
            kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
            if e["kind"] == "tool" and e.get("title"):
                if acp.is_memory_tool({"title": e["title"]}):
                    memory_tools += 1
                else:
                    other_tools += 1
            if e["kind"] == "permission":
                choice = str(e.get("choice", "")).casefold()
                key = "allowed" if "allow" in choice else ("cancelled" if choice == "cancelled" else "rejected")
                choices[key] += 1
        answer = " ".join(e.get("text", "") for e in c["events"] if e["kind"] == "text")
        cited = acp.verify_citations(store, answer)
        chats.append({
            "id": _id(store, "chat", c["id"]), "agent": c["agent"] if c["agent"] in _known_agents() else "custom",
            "day": datetime.fromtimestamp(c["started"]).date().isoformat(),
            "turns": kinds.get("user", 0), "tool_calls_memory": memory_tools, "tool_calls_other": other_tools,
            "permissions": choices, "citations_verified": len(cited["verified"]),
            "citations_unverified": len(cited["unverified"]),
        })

    reads = [{"client": _client(row[0]), "tool": row[1], "outcome": row[2].split(":")[0], "count": row[3]}
             for row in store.db.execute(
                 "SELECT client,tool,outcome,count(*) FROM agent_access WHERE at >= ? GROUP BY client,tool,outcome",
                 (start,))]
    sources = store.sources()
    kinds = {}
    for s in sources:
        kinds[s.get("kind", "other")] = kinds.get(s.get("kind", "other"), 0) + 1

    body = {
        "schema": SCHEMA, "version": VERSION, "app_version": _version(),
        "platform": {"posix": "mac" if os.uname().sysname == "Darwin" else os.uname().sysname.lower()}
        if hasattr(os, "uname") else {"posix": "windows"},
        "workspace": _id(store, "workspace", "workspace"),
        "period": {"from": min(per_day), "to": max(per_day), "days": days},
        "recording": {"on": rec_cfg["on"], "excluded_apps": len(rec_cfg["apps"]),
                      "excluded_sites": len(rec_cfg["sites"]), "interval": rec_cfg["interval"]},
        "learning": store.setting("learning") == "on",
        "days": per_day,
        "sources": {"total": len(sources), "shared_with_agents": sum(1 for s in sources if s.get("agent")),
                    "by_kind": kinds},
        "recommendations": recommendations,
        "drafts": runs,
        "chats": chats,
        "agent_reads": reads,
    }
    return body


def _reason(text):
    """Withholding reasons keep their category, never their details."""
    if not text:
        return None
    for key in ("dormant", "dismissed", "policy", "evidence", "days", "sources", "destination"):
        if key in text.lower():
            return key
    return "other"


def _known_agents():
    from .agent_catalog import IDS
    return set(IDS)


def _client(name):
    name = str(name or "").casefold()
    for known in ("claude", "codex", "gemini", "antigravity", "hermes", "copilot", "terminal brief", "hosted",
                  "cursor", "goose", "opencode", "qwen", "kiro", "amp", "cline", "auggie", "mistral", "devin",
                  "kilo", "droid"):
        if known in name:
            return known
    return "other"


def digest_of(body):
    return hashlib.sha256(canonical(body)).hexdigest()


def preview(store, days=14):
    body = build(store, days)
    return {"digest": digest_of(body), "body": body}


def export(store, days, digest, output):
    from pathlib import Path

    body = build(store, days)
    if digest_of(body) != digest:
        raise ValueError("the signals changed since you previewed them; preview again")
    target = Path(output).expanduser()
    with target.open("x", encoding="utf-8") as handle:
        json.dump({"digest": digest, "exported_at": int(time.time()), "body": body}, handle, indent=2, sort_keys=True)
    return {"path": str(target.resolve()), "digest": digest, "bytes": target.stat().st_size}
