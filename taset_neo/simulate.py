"""Synthetic workdays for testing recommendations without anyone's real data.

Each persona has routines (app sequences it repeats on most days) and noise (one-off work).
``run`` writes N days of readings through the real recording pipeline into a separate
workspace, with learning on, so the real pattern detector and safety review run on them.
``evaluate`` scores what Taset recommended against the routines that were planted: found,
missed, and recommended-but-not-planted.

    taset --workspace sim simulate support --days 10
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta

from . import activity, workflows
from .activity import ActivitySession, Reading

PERSONAS = {
    "support": {
        "role": "Customer support agent",
        "routines": [
            {"name": "Ticket to CRM lookup", "p": 0.9, "steps": [
                ("com.zendesk.desktop", "Ticket #{n} · {customer}", "Customer {customer} reports login loop after SSO change. Priority high."),
                ("com.google.chrome", "{customer} · Accounts · CRM", "{customer} account owner {owner}. Plan Enterprise. Renewal {month}."),
            ]},
            {"name": "Escalate in Slack", "p": 0.8, "steps": [
                ("com.google.chrome", "{customer} · Accounts · CRM", "{customer} account owner {owner}. Open incidents 2."),
                ("com.tinyspeck.slackmacgap", "#support-escalations", "Escalating {customer} login loop to on-call, ticket #{n}."),
            ]},
        ],
        "searches": ["SSO login loop runbook"],
        "noise": [("com.apple.mail", "Inbox", "Lunch order for Friday team event."),
                  ("com.apple.Safari", "News", "Weekly industry newsletter about support tooling."),
                  ("com.apple.Notes", "Notes", "Remember to update my PTO calendar.")],
    },
    "finance": {
        "role": "Accounts payable clerk",
        "routines": [
            {"name": "Invoice to ERP entry", "p": 0.9, "steps": [
                ("com.apple.Preview", "Invoice {n}.pdf", "Invoice {n} from {vendor}. Amount due {amount}. Terms net 30."),
                ("com.google.chrome", "AP · New bill · ERP", "Vendor {vendor}. Bill {n}. Amount {amount}. GL 6100."),
            ]},
            {"name": "Approval request", "p": 0.7, "steps": [
                ("com.google.chrome", "AP · New bill · ERP", "Bill {n} awaiting approval over threshold."),
                ("com.microsoft.Outlook", "Approval needed", "Hi {owner}, please approve bill {n} for {vendor}, {amount}."),
            ]},
        ],
        "searches": ["vendor payment terms policy"],
        "noise": [("com.microsoft.Excel", "Budget.xlsx", "Q3 travel budget review draft."),
                  ("com.apple.mail", "Inbox", "Benefits enrollment closes soon.")],
    },
    "engineer": {
        "role": "Software engineer",
        "routines": [
            {"name": "Issue to code", "p": 0.85, "steps": [
                ("com.linear", "ENG-{n} · {customer} export fails", "Export to CSV fails for {customer} with timeout after 30s."),
                ("com.microsoft.VSCode", "export.py", "def export_csv(rows): stream rows in batches of 500 to avoid timeouts"),
            ]},
            {"name": "Tests then PR", "p": 0.8, "steps": [
                ("com.microsoft.VSCode", "test_export.py", "test_export_large_account passed 12 tests in 4.2s"),
                ("com.google.chrome", "Pull request #{n} · GitHub", "Fix export timeout for large accounts. Reviewers {owner}."),
            ]},
        ],
        "searches": ["export timeout large accounts"],
        "noise": [("com.tinyspeck.slackmacgap", "#random", "Anyone up for coffee at 3?"),
                  ("com.apple.Safari", "Docs", "Reading about Postgres partitioning strategies.")],
    },
}

CUSTOMERS = ["Northwind", "Contoso", "Globex", "Initech", "Umbrella", "Hooli", "Vandelay", "Stark"]
OWNERS = ["Priya", "Marcus", "Lena", "Tomas", "Aiko", "Sam"]
VENDORS = ["Acme Supplies", "Blue Ocean Freight", "Kite Office", "Delta Print"]


class _Replay:
    name, method, max_backoff = "simulated", "simulated", 1

    def __init__(self, readings):
        self.readings = list(readings)

    def sample(self, allowed, excluded=frozenset()):
        return self.readings.pop(0) if self.readings else activity.NOT_FOCUSED


class _Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


def _fill(text, rnd, n):
    return text.format(n=n, customer=rnd.choice(CUSTOMERS), owner=rnd.choice(OWNERS),
                       vendor=rnd.choice(VENDORS), amount=f"${rnd.randint(120, 9800):,}.00",
                       month=rnd.choice(["March", "June", "September"]))


def plan_day(persona, day, rnd, interval=10):
    """The readings of one simulated day, in order, with timestamps on that day."""
    spec = PERSONAS[persona]
    moment = datetime.combine(day, datetime.min.time()).astimezone().replace(hour=9) + timedelta(minutes=rnd.randint(0, 40))
    out, planted = [], []
    blocks = [("routine", r) for r in spec["routines"] if rnd.random() < r["p"]]
    blocks += [("noise", n) for n in rnd.sample(spec["noise"], k=min(len(spec["noise"]), 2))]
    rnd.shuffle(blocks)
    for kind, block in blocks:
        n = rnd.randint(1000, 9999)
        steps = block["steps"] if kind == "routine" else [block]
        if kind == "routine":
            planted.append(block["name"])
        for app, title, text in steps:
            moment += timedelta(seconds=interval)
            out.append(Reading(app, _fill(title, rnd, n), activity.iso(moment), _fill(text, rnd, n), None,
                               "simulated"))
        moment += timedelta(minutes=rnd.randint(8, 40))
    return out, planted


def run(store, persona, days=10, seed=7, end=None):
    """Write ``days`` simulated workdays ending ``end`` (default today) into ``store``."""
    if persona not in PERSONAS:
        raise ValueError(f"choose a persona: {', '.join(PERSONAS)}")
    if not 1 <= days <= 60:
        raise ValueError("choose 1 to 60 days")
    if store.sources() and store.setting("simulated") != "1":
        raise ValueError("this workspace holds real sources; simulate into a new one, for example --workspace sim")
    with store.tx():
        store.setting_set("simulated", "1")
        store.setting_set("learning", "on")
    rnd = random.Random(seed)
    end = end or datetime.now().astimezone().date()
    planted_days = {}
    total = 0
    for offset in range(days - 1, -1, -1):
        day = end - timedelta(days=offset)
        readings, planted = plan_day(persona, day, rnd)
        clock = _Clock()
        session = ActivitySession(store, activity.ALL, activity.MAX_SECONDS, 10, _Replay(readings),
                                  clock=clock, sleep=clock.sleep)
        session.grant(session.scope_text())
        total += session.run()["observations"]
        for name in planted:
            planted_days.setdefault(name, set()).add(day.isoformat())
        for query in PERSONAS[persona]["searches"]:
            if rnd.random() < 0.8:
                found = store.search(query, learn=False)
                stamp = datetime.combine(day, datetime.min.time()).astimezone().replace(hour=11).timestamp()
                with store.tx():
                    workflows.remember(store, query, found.get("items", []), when=stamp)
    return {"persona": persona, "role": PERSONAS[persona]["role"], "days": days, "readings": total,
            "planted": {k: len(v) for k, v in planted_days.items()}}


def evaluate(store, persona):
    """Score recommendations against the planted routines."""
    from .automations import recommendations

    spec = PERSONAS[persona]
    shown = recommendations(store)
    withheld = [r for r in recommendations(store, include_withheld=True) if not r["review"]["shown"]]
    found, matched = [], set()
    for rec in shown:
        stages = [str(x) for x in (rec.get("stages") or [])]
        hit = None
        if rec["kind"] == "repeated_app_sequence" and len(stages) == 2:
            for routine in spec["routines"]:
                apps = [activity.app_label(step[0]) for step in routine["steps"]]
                if all(stage.startswith(app + " · ") or stage == app for stage, app in zip(stages, apps)):
                    hit = routine["name"]
                    break
        elif rec["kind"] == "repeated_lookup":
            hit = "search: " + rec.get("query", "")
        found.append({"kind": rec["kind"], "what": rec.get("query", "")[:120], "days": rec["observed_days"],
                      "strength": rec["review"].get("strength"), "matches": hit})
        if hit:
            matched.add(hit)
    expected = {r["name"] for r in spec["routines"]}
    routines = expected
    return {
        "persona": persona,
        "recommended": len(shown),
        "found_routines": sorted(routines & matched),
        "missed_routines": sorted(routines - matched),
        "unplanted_recommendations": [f for f in found if not f["matches"]],
        "withheld": [{"what": w.get("query", "")[:120], "why": w["review"]["withheld_because"]} for w in withheld],
        "recommendations": found,
    }
