"""How long recordings are kept on this Mac. The owner chooses; the default keeps everything.

Only what Taset collects by itself is removed: screen recordings and agent work. Notes, imported
files and meetings are the owner's own additions and stay until they delete them. A recording's age
is the time of its newest reading, not when it was last shared or re-saved.
"""

import time

CHOICES = ((0, "Forever"), (30, "30 days"), (90, "90 days"), (180, "6 months"), (365, "1 year"))


def days(store):
    try:
        value = int(store.setting("keep_days", "0") or 0)
    except ValueError:
        return 0
    return value if value in dict(CHOICES) else 0


def configure(store, keep_days):
    if int(keep_days) not in dict(CHOICES):
        raise ValueError("choose one of: " + ", ".join(str(d) for d, _ in CHOICES) + " (0 keeps everything)")
    with store.tx():
        store.setting_set("keep_days", str(int(keep_days)))
    return {"keep_days": days(store)}


def expired(store, now=None, keep_days=None):
    """Ids of recordings and agent sessions whose newest evidence is older than the kept period."""
    from . import activity, agent_traces
    keep = days(store) if keep_days is None else int(keep_days)
    if not keep:
        return []
    cutoff = (time.time() if now is None else now) - keep * 86400
    rows = store.db.execute(
        """SELECT s.id, s.metadata FROM source s WHERE COALESCE(
             (SELECT max(e.at) FROM event_time e JOIN span p ON p.id=e.span WHERE p.source=s.id), s.changed) < ?""",
        (cutoff,)).fetchall()
    prefixes = (activity.SOURCE_PREFIX, agent_traces.SOURCE_PREFIX)
    return [r["id"] for r in rows if str(store.open(r["id"], r["metadata"])["name"]).startswith(prefixes)]


def prune(store, now=None):
    """Delete what is past the kept period. Returns how many sources were removed."""
    gone = 0
    for sid in expired(store, now):
        try:
            store.delete(sid)
            gone += 1
        except ValueError:  # deleted meanwhile
            continue
    return {"keep_days": days(store), "deleted": gone}


def size(store):
    """Bytes the workspace's memory uses on disk."""
    total = 0
    for name in ("memory.db", "memory.db-wal"):
        try:
            total += (store.directory / name).stat().st_size
        except OSError:
            pass
    return total
