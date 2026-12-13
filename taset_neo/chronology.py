"""Index source-reported time independently of local ingestion time."""

from datetime import datetime


def instant(value):
    if not value:
        return None
    if not isinstance(value, str):
        raise ValueError("use an ISO timestamp with a timezone")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("include a timezone in the ISO timestamp")
    return dt.timestamp()


def index(store, ref, span):
    try:
        at = instant(span.get("recorded_at") or span.get("captured_at"))
    except (ValueError, OverflowError):
        return
    if at is not None:
        store.db.execute("INSERT INTO event_time(span,at) VALUES(?,?)", (ref, at))


def initialize(store):
    if store.setting("event_time_version") == "1":
        return
    with store.tx():
        if store.setting("event_time_version") == "1":
            return
        store.db.execute(
            "CREATE TABLE IF NOT EXISTS event_time(span TEXT PRIMARY KEY REFERENCES span(id) ON DELETE CASCADE, at REAL NOT NULL)"
        )
        store.db.execute("CREATE INDEX IF NOT EXISTS event_time_at ON event_time(at)")
        for row in store.db.execute("SELECT id,body FROM span"):
            index(store, row["id"], store.open(row["id"], row["body"]))
        store.setting_set("event_time_version", "1")
