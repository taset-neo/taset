"""Append-only record of every agent read: who asked, which tool, what came back.

Requests and returned citations are encrypted like all workspace content. Each
row carries a keyed chain value over the previous row, so a deleted, reordered or
edited row is detected by ``verify``. Deleting a source does not delete its audit
rows: they keep only citation identifiers, never the excerpt text.
"""

import json
import re
import time

from .common import canonical

CITATION = re.compile(r"\b[0-9a-f]{32}\.\d+\.\d+\b")


def initialize(store):
    store.db.executescript("""
    CREATE TABLE IF NOT EXISTS agent_access(
      seq INTEGER PRIMARY KEY, at REAL NOT NULL, client TEXT NOT NULL, tool TEXT NOT NULL,
      outcome TEXT NOT NULL, returned INTEGER NOT NULL, request BLOB NOT NULL,
      citations BLOB NOT NULL, chain TEXT NOT NULL);
    """)


def citations_in(result):
    """Every citation identifier an agent received in one response."""
    return sorted(set(CITATION.findall(json.dumps(result, default=str))))


def _link(store, previous, seq, at, client, tool, outcome, request, refs):
    body = canonical([previous, seq, round(at, 6), client, tool, outcome, request, refs])
    return store.tag("audit-chain", body)


def record(store, client, tool, request, result=None, error=None):
    refs = citations_in(result) if result is not None else []
    outcome = "error: " + str(error)[:120] if error is not None else ("returned" if refs else "empty")
    client = (client or "unknown")[:60]
    request = {k: v for k, v in (request or {}).items() if v not in (None, "", [])}
    with store.tx():
        last = store.db.execute("SELECT seq,chain FROM agent_access ORDER BY seq DESC LIMIT 1").fetchone()
        seq = (last["seq"] + 1) if last else 1
        previous = last["chain"] if last else ""
        at = time.time()
        chain = _link(store, previous, seq, at, client, tool, outcome, request, refs)
        store.db.execute(
            "INSERT INTO agent_access VALUES(?,?,?,?,?,?,?,?,?)",
            (seq, at, client, tool, outcome, len(refs),
             store.seal(f"audit-request-{seq}", request),
             store.seal(f"audit-citations-{seq}", refs), chain),
        )
    return seq


def entries(store, since=None, client=None, limit=500):
    rows = store.db.execute(
        "SELECT * FROM agent_access WHERE at >= ? AND (? IS NULL OR client = ?) ORDER BY seq DESC LIMIT ?",
        (since or 0, client, client, limit),
    )
    names = {s["id"]: s["name"] for s in store.sources()}
    out = []
    for row in rows:
        refs = store.open(f"audit-citations-{row['seq']}", row["citations"])
        out.append({
            "seq": row["seq"],
            "at": row["at"],
            "client": row["client"],
            "tool": row["tool"],
            "outcome": row["outcome"],
            "request": store.open(f"audit-request-{row['seq']}", row["request"]),
            "citations": refs,
            "sources": sorted({names.get(r.split(".")[0], "deleted source") for r in refs}),
        })
    return out


def verify(store):
    previous, count = "", 0
    for row in store.db.execute("SELECT * FROM agent_access ORDER BY seq"):
        count += 1
        if row["seq"] != count:
            return {"ok": False, "entries": count - 1, "problem": f"row {count} is missing"}
        request = store.open(f"audit-request-{row['seq']}", row["request"])
        refs = store.open(f"audit-citations-{row['seq']}", row["citations"])
        expected = _link(store, previous, row["seq"], row["at"], row["client"], row["tool"],
                         row["outcome"], request, refs)
        if expected != row["chain"]:
            return {"ok": False, "entries": count, "problem": f"row {row['seq']} was altered"}
        previous = row["chain"]
    return {"ok": True, "entries": count}


def stats(store, days=7):
    since = time.time() - days * 86400
    by_client = dict(store.db.execute(
        "SELECT client,count(*) FROM agent_access WHERE at >= ? GROUP BY client", (since,)))
    returned = store.db.execute(
        "SELECT coalesce(sum(returned),0) FROM agent_access WHERE at >= ?", (since,)).fetchone()[0]
    return {"days": days, "requests": sum(by_client.values()), "by_client": by_client,
            "citations_returned": returned}


def export(store, path):
    from pathlib import Path

    rows = list(reversed(entries(store, limit=1_000_000)))
    target = Path(path).expanduser()
    with target.open("x", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"exported": len(rows), "path": str(target.resolve()), "verified": verify(store)}
