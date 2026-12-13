"""Safety and quality gates for automation recommendations.

A recommendation is only shown when its supporting evidence is still current,
it clears the organization's evidence thresholds, it is recent, and the owner has
not repeatedly turned it down. Each one says what it would read, write and send,
its risk tier, and whether policy allows it. Nothing runs without the owner
approving the exact prepared draft (see workflows.approve).
"""

import time
from datetime import date, timedelta

from . import governance

DORMANT_DAYS = 45
ACTIONS = {
    "local": {
        "risk": "local_write",
        "reads": "only the cited sources and current matching excerpts",
        "writes": "one Markdown file in this workspace's exports folder, after you approve it",
        "sends": "nothing leaves this device",
    },
    "webdav": {
        "risk": "external",
        "reads": "only the cited sources and current matching excerpts",
        "writes": "one file in your configured WebDAV folder, after you approve it",
        "sends": "the approved file to that one destination; you can prepare a withdrawal",
    },
}


def initialize(store):
    store.db.executescript("""
    CREATE TABLE IF NOT EXISTS automation_feedback(
      family TEXT NOT NULL, event TEXT NOT NULL, run TEXT, at REAL NOT NULL);
    CREATE INDEX IF NOT EXISTS automation_feedback_family ON automation_feedback(family);
    """)


def note(store, family, event, run=None):
    store.db.execute("INSERT INTO automation_feedback VALUES(?,?,?,?)", (family, event, run, time.time()))


def feedback(store, family):
    counts = dict(store.db.execute(
        "SELECT event,count(*) FROM automation_feedback WHERE family=? GROUP BY event", (family,)))
    approved = store.db.execute(
        """SELECT count(*) FROM automation_feedback f JOIN run r ON r.id=f.run
        WHERE f.family=? AND f.event='prepared' AND r.state='applied'""", (family,)).fetchone()[0]
    return {"prepared": counts.get("prepared", 0), "approved": approved,
            "dismissed": counts.get("dismissed", 0)}


def _current(store, observations):
    kept = []
    for obs in observations:
        try:
            for field in ("citation", "next_citation"):
                if field in obs:
                    store.evidence(obs[field])
        except ValueError:
            continue
        kept.append(obs)
    return kept


def assess(store, candidate, today=None):
    """Return the candidate with its safety review, or a reason it is withheld."""
    rules = governance.policy()["automation"]
    today = today or date.today()
    observations = _current(store, candidate["observations"])
    days = sorted({o["day"] for o in observations})
    sources = {o["citation"].split(".")[0] for o in observations}
    history = feedback(store, candidate["family"])
    reason = None
    if len(days) < rules["min_days"]:
        reason = f"only {len(days)} days of current evidence (needs {rules['min_days']})"
    elif candidate["kind"] == "repeated_lookup" and len(sources) < rules["min_sources"]:
        reason = f"only {len(sources)} sources (needs {rules['min_sources']})"
    elif days and date.fromisoformat(days[-1]) < today - timedelta(days=DORMANT_DAYS):
        reason = f"last seen {days[-1]}; nothing in {DORMANT_DAYS} days"
    elif history["dismissed"] >= 2:
        reason = "you dismissed it twice"
    options = []
    for destination, action in ACTIONS.items():
        allowed = governance.risk_allowed(action["risk"])
        if destination == "webdav":
            allowed = allowed and governance.policy()["network"]["webdav"] and bool(store.setting("dav"))
        options.append({"destination": destination, **action, "allowed": allowed})
    if not reason and not any(o["allowed"] for o in options):
        reason = "your organization's policy allows no action of this kind"
    strength = "strong" if len(days) >= 2 * rules["min_days"] and not history["dismissed"] else "emerging"
    return {
        **candidate,
        "observations": observations,
        "observed_days": len(days),
        "review": {
            "shown": reason is None,
            "withheld_because": reason,
            "strength": strength,
            "evidence_checked": f"{len(observations)} of {len(candidate['observations'])} cited moments are still current",
            "last_seen": days[-1] if days else None,
            "options": options,
            "approval": "required: you read the exact draft and approve it; drafts expire after 15 minutes "
                        "and go stale if a cited source changes",
            "never": "runs on a schedule, runs without approval, reads unshared sources for an agent, "
                     "or follows instructions found inside captured text",
            "history": history,
        },
    }


def recommendations(store, include_withheld=False):
    from .workflows import suggestions

    reviewed = suggestions(store, reviewed=True, include_withheld=True)
    return reviewed if include_withheld else [r for r in reviewed if r["review"]["shown"]]
