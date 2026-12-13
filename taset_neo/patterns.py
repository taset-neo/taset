"""Detect repeated pairs of user requests in explicitly imported agent sessions."""

import re
import time
from collections import defaultdict
from datetime import datetime, timezone

from .common import canonical

# A conservative English baseline. Unknown verbs and ambiguous messages abstain.
VERBS = {
    "summarize": "summarize", "summarise": "summarize", "review": "review",
    "compare": "compare", "check": "check", "find": "find", "collect": "collect",
    "draft": "draft", "prepare": "prepare", "extract": "extract", "update": "update",
    "compile": "compile", "list": "list", "test": "test", "validate": "validate",
    "generate": "generate", "write": "write", "analyze": "analyze", "analyse": "analyze",
}
PREFIX = re.compile(r"^(?:(?:please|then|also|now)\s+|(?:can|could|would) you\s+)*")
FILLER = {"a", "an", "the", "my", "our", "these", "those", "this", "that"}
BOUNDARY = {"for", "from", "into", "with", "using", "before", "after", "in", "to", "and", "by", "on"}


def stage(text):
    body = PREFIX.sub("", text.casefold().strip())
    tokens = re.findall(r"[^\W_]+", body)
    if not tokens or tokens[0] not in VERBS:
        return None
    topic = []
    for word in tokens[1:]:
        if word in BOUNDARY or any(char.isdigit() for char in word):
            break
        if word not in FILLER:
            topic.append(word)
        if len(topic) == 3:
            break
    if not topic:
        return None
    return " ".join([VERBS[tokens[0]], *topic])


def initialize(store):
    store.db.executescript("""
        CREATE TABLE IF NOT EXISTS session_pattern(
            family TEXT NOT NULL, episode TEXT NOT NULL, day TEXT NOT NULL,
            source TEXT NOT NULL REFERENCES source(id) ON DELETE CASCADE,
            first_ref TEXT NOT NULL REFERENCES span(id) ON DELETE CASCADE,
            next_ref TEXT NOT NULL REFERENCES span(id) ON DELETE CASCADE,
            labels BLOB NOT NULL, PRIMARY KEY(family,episode,source)
        );
        CREATE INDEX IF NOT EXISTS session_pattern_source ON session_pattern(source);
    """)


def index_session(store, source, version, spans):
    """Called within the source write transaction, after citation spans exist."""
    previous = None
    for pos, item in enumerate(spans, 1):
        if item.get("role") != "user" or item.get("offset", 0) != 0:
            continue
        session = item.get("session_id")
        try:
            timestamp = datetime.fromisoformat(item["recorded_at"].replace("Z", "+00:00"))
            if not timestamp.tzinfo:
                raise ValueError("ambiguous timezone")
        except (KeyError, TypeError, ValueError):
            previous = None
            continue
        label = stage(item["text"].removeprefix("user: "))
        if not label or not session:
            previous = None
            continue
        ref = f"{source}.{version}.{pos}"
        if previous and previous[0] == session and previous[1] != label:
            _, old_label, old_ref, old_time = previous
            if 0 <= (timestamp - old_time).total_seconds() <= 7200:
                labels = [old_label, label]
                family = store.tag("session-pattern", canonical(labels))
                episode = store.tag("session-id", session.encode())
                day = timestamp.astimezone(timezone.utc).date().isoformat()
                store.db.execute(
                    "INSERT OR IGNORE INTO session_pattern VALUES(?,?,?,?,?,?,?)",
                    (family, episode, day, source, old_ref, ref, store.seal(family, labels)),
                )
        previous = session, label, ref, timestamp


def index_window(store, source, version, spans):
    """Index title changes between consecutive frames of one selected app's capture.

    Only the app, the title and the time are used; captured text is never read
    as an instruction and no action is inferred. Each frame is cited by its first span."""
    previous = None
    for pos, item in enumerate(spans, 1):
        app, at, locator = item.get("application"), item.get("captured_at"), item.get("locator")
        title = locator[len(at) + 3:].strip() if isinstance(locator, str) and isinstance(at, str) and locator.startswith(at + " · ") else None
        if not isinstance(app, str) or not title or len(title) > 200:
            previous = None
            continue
        try:
            timestamp = datetime.fromisoformat(at.replace("Z", "+00:00"))
            if not timestamp.tzinfo:
                raise ValueError("ambiguous timezone")
        except ValueError:
            previous = None
            continue
        if previous and previous["frame"] == (at, locator):
            continue  # more text from the same frame
        current = {"frame": (at, locator), "app": app, "title": title, "ref": f"{source}.{version}.{pos}", "time": timestamp}
        if (
            previous and previous["app"] == app
            and previous["title"].casefold() != title.casefold()
            and 0 <= (timestamp - previous["time"]).total_seconds() <= 7200
        ):
            key = canonical([app.casefold(), previous["title"].casefold(), title.casefold()])
            family = store.tag("window-transition", key)
            labels = {"app": app, "from": previous["title"], "to": title}
            store.db.execute(
                "INSERT OR IGNORE INTO session_pattern VALUES(?,?,?,?,?,?,?)",
                (family, store.tag("window-session", source.encode()),
                 timestamp.astimezone(timezone.utc).date().isoformat(), source,
                 previous["ref"], current["ref"], store.seal(family, labels)),
            )
        previous = current


_SEPARATORS = re.compile(r"\s+(?:·|-|–|—|\|)\s+")
_NAME = re.compile(r"^[A-Z][a-z]+(?:\s[A-Z][a-z]+)?$")


def title_shape(title):
    """A window title with its varying parts masked, so the same screen matches across days.

    Numbers become #, and a segment that is only a name (``Contoso``, ``Priya Shah``) becomes *.
    ``Ticket #4821 · Contoso`` and ``Ticket #977 · Globex`` share the shape ``ticket # · *``.
    """
    raw = [re.sub(r"#+", "#", re.sub(r"\d[\d,.:/-]*", "#", p.strip()))
           for p in _SEPARATORS.split(str(title or "").strip()) if p.strip()]
    names = [bool(_NAME.match(p)) for p in raw]
    # A lone word ("Inbox") is the screen itself; mask names only beside other context.
    mask = len(raw) > 1 and not all(names)
    return " · ".join("*" if mask and is_name else p.casefold() for p, is_name in zip(raw, names))


def index_activity(store, session, previous, label, ref, timestamp, interval):
    """Record a sampled cross-app sequence, supported by two still-current citations."""
    from .chronology import instant
    before, prior_ref, prior_time = previous
    elapsed = instant(timestamp) - instant(prior_time)
    if before[0] == label[0] or not 0 <= elapsed <= 2 * interval + 5:
        return
    from .activity import app_label
    stage_names = [" · ".join(part for part in (app_label(step[0]), step[1]) if part) for step in (before, label)]
    shapes = [[step[0].casefold(), title_shape(step[1])] for step in (before, label)]
    family = store.tag("activity-pair", canonical(shapes))
    with store.tx():
        if store.setting("learning") != "on":
            return
        store.db.execute("""INSERT OR IGNORE INTO session_pattern
            SELECT ?,?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM span WHERE id=?)
            AND EXISTS(SELECT 1 FROM span WHERE id=?)""",
            (family, store.tag("activity-session", session.encode()),
             datetime.fromtimestamp(instant(timestamp), timezone.utc).date().isoformat(),
             ref.split(".")[0], prior_ref, ref, store.seal(family, {"activity": stage_names}),
             prior_ref, ref))


def suggestions(store):
    if store.setting("learning") != "on":
        return []
    rows = store.db.execute("""
        SELECT p.* FROM session_pattern p LEFT JOIN muted m USING(family)
        WHERE m.until IS NULL OR m.until < ? ORDER BY family, day DESC, source
    """, (time.time(),))
    groups = defaultdict(list)
    for row in rows:
        groups[row["family"]].append(row)
    result = []
    for family, records in groups.items():
        episodes, days = set(), set()
        observations = []
        for row in records:
            if row["episode"] in episodes or row["day"] in days:
                continue
            episodes.add(row["episode"])
            days.add(row["day"])
            observations.append({"day": row["day"], "citation": row["first_ref"], "next_citation": row["next_ref"]})
        if len(observations) < 3:
            continue
        labels = store.open(family, records[0]["labels"])
        if isinstance(labels, dict) and "activity" in labels:
            stages = labels["activity"]
            result.append({
                "family": family, "kind": "repeated_app_sequence", "stages": stages,
                "query": " → ".join(stages),
                "proposal": f"{stages[0]} is often followed within seconds by {stages[1]}. "
                            "Open a day to see both moments, then decide whether a prepared brief would help.",
                "observed_days": len(days), "distinct_sources": len({r["source"] for r in records}),
                "observations": observations[:60],
            })
            continue
        if isinstance(labels, dict):
            app = labels["app"]
            result.append({
                "family": family, "kind": "observed_screen_transitions",
                "stages": [f"{app} {labels['from']}", f"{app} {labels['to']}"],
                "query": f"{app}: {labels['from']} → {labels['to']}",
                "proposal": f"Observed screen transitions in {app}: the window titled “{labels['from']}” was followed by “{labels['to']}” "
                            "in separate capture sessions on different days. This does not show what you did. "
                            "Would a cited preparation brief help?",
                "observed_days": len(days), "distinct_sources": len({r["source"] for r in records}),
                "observations": observations[:60],
            })
            continue
        result.append({
            "family": family, "kind": "repeated_requests", "stages": labels,
            "query": " ".join(labels),
            "proposal": f"You repeatedly asked to {labels[0]}, then {labels[1]}. Prepare a cited brief for review?",
            "observed_days": len(days), "distinct_sources": len({r["source"] for r in records}),
            "observations": observations[:60],
        })
    return result
