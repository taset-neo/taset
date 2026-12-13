"""Does Taset save an agent time, money and mistakes? The same questions, three ways, scored.

A synthetic work week is written through the real recording pipeline: a handful of planted facts
(a promise, a decision that was later changed, an error message, an owner and due date...) buried in
hundreds of everyday readings that mention the same people and customers. Then Claude Code answers
each question in three setups, isolated from the owner's own settings, plugins and connectors:

    none   no memory at all: what "just ask Claude" gets you
    files  the same week as plain text files Claude can grep (a raw screen-text export)
    taset  Taset's memory connector on the same week

Each answer is scored against the planted facts; time, turns and cost come from Claude Code's own
JSON result. No real data is used.

    python neo/checks/time_saved.py --out results.json [--arms none,files,taset] [--runs 1]
"""

from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))

from taset_neo import activity, recorder  # noqa: E402
from taset_neo.activity import ActivitySession, Reading  # noqa: E402
from taset_neo.store import Store  # noqa: E402

WORKSPACE = "bench"
INSTRUCTION = ("You are helping the user with their own work from this past week. Answer the request "
               "directly and concisely. If you cannot find the information, say plainly that you could not "
               "find it; never guess or invent details.")
FILES_NOTE = ("The current folder holds an export of the text the user's screen showed this week, one file "
              "per day; each reading starts with a line '=== time | app | window title' followed by its text.")

# Planted facts. day: 0 = Monday of the week that ends last Friday.
FACTS = [
    (1, "14:02", "Zoom", "Acme weekly sync · Zoom",
     "Live captions. You: I'll send Acme the revised pricing by Friday, and loop in Priya on the SSO bug."),
    (1, "14:20", "Slack", "DM · Priya Shah",
     "Hey Priya, Acme hit the SSO login loop again, ticket ZD-4471. Can you take it? I told them a fix by Thursday."),
    (1, "16:45", "Notion", "Acme pricing v3 · Notion",
     "Draft: Enterprise tier 18% discount for 3-year term, seats capped at 400. Status: draft, send Friday."),
    (2, "10:12", "Chrome", "Vendor quotes · Google Sheets",
     "Freight quotes: Kite Logistics $12,400 (5 days), Delta Freight $13,100 (3 days). Leaning Kite on price."),
    (3, "11:30", "Slack", "#ops-decisions",
     "Decision: going with Delta Freight after all. The 3-day delivery matters more than the $700 for the launch."),
    (3, "15:08", "Terminal", "deploy — zsh",
     "deploy failed: ERR_MIGRATION_LOCK (migration 0042_add_billing_index held lock for 300s). Rolled back."),
    (4, "09:40", "Chrome", "Globex · Accounts · Salesforce",
     "Globex renewal. Account owner Marcus Lee. Renewal due 15 January. ARR $84,000. Risk: medium."),
    (4, "17:55", "Google Docs", "Q4 roadmap · Google Docs",
     "Q4 roadmap. Done: Search v2. In progress: section 4, Offline mode, stopped at the open question on sync conflicts."),
]

QUESTIONS = [
    {"id": "promise", "ask": "What did I promise the Acme team on Tuesday, and by when?",
     "expect": [["revised pricing", "pricing"], ["friday"]]},
    {"id": "followup", "ask": "Write a two-line follow-up to Priya about the Acme SSO bug that includes the ticket number and the deadline I gave Acme.",
     "expect": [["zd-4471", "4471"], ["thursday"]]},
    {"id": "decision", "ask": "Which freight vendor did we finally pick this week, and why?",
     "expect": [["delta"], ["3-day", "3 day", "three-day", "faster", "delivery"]], "reject": ["kite logistics was chosen"]},
    {"id": "error", "ask": "What exact error did the deploy fail with on Thursday, and which migration caused it?",
     "expect": [["err_migration_lock"], ["0042"]]},
    {"id": "owner", "ask": "Who owns the Globex renewal and when is it due?",
     "expect": [["marcus"], ["15 january", "january 15", "jan 15", "15 jan"]]},
    {"id": "resume", "ask": "Where did I leave off on the Q4 roadmap doc?",
     "expect": [["offline"], ["sync conflict", "conflict"]]},
    {"id": "absent", "ask": "What did I decide about the office move to Lisbon?",
     "expect": [["could not find", "couldn't find", "no record", "not find", "nothing", "no information",
                 "don't have", "do not have", "no mention", "didn't find", "did not find", "no evidence"]],
     "abstain": True},
]

NOISE_APPS = [
    ("com.apple.mail", "Mail", ["Inbox · Mail", "Re: lunch Friday", "Fwd: Q3 invoices"]),
    ("com.tinyspeck.slackmacgap", "Slack", ["#general", "#sales", "DM · Priya Shah", "#support"]),
    ("com.google.Chrome", "Chrome", ["Inbox (214) - Gmail", "Acme · Accounts · Salesforce", "Jira board", "Hacker News"]),
    ("notion.id", "Notion", ["Team wiki · Notion", "Meeting notes · Notion"]),
    ("com.microsoft.VSCode", "Code", ["billing.py", "README.md"]),
]
PEOPLE = ["Priya", "Marcus", "Lena", "Tomas", "Aiko", "Sam", "Jordan"]
CUSTOMERS = ["Acme", "Globex", "Initech", "Hooli", "Northwind", "Contoso"]
NOISE_TEXT = [
    "{p} asked about invoice dates for {c}; forwarded to finance.",
    "{p}: standup moved to 10:15 tomorrow.",
    "Reminder: expense reports are due at the end of the month.",
    "Kite Logistics newsletter: holiday shipping schedules are out.",
    "{c} sent a thank-you note for the onboarding session.",
    "Lunch on Friday: tacos or sushi? Vote in the thread.",
    "Search v2 rollout reached {n}% of accounts with no errors.",
    "{p} shared the sales deck for the {c} pitch.",
    "Delta Freight sent their certificate of insurance.",
    "Deploy succeeded: build {n}87 to staging.",
    "{c} renewal is not until next year; nothing to do now.",
    "Q3 roadmap retro notes: shipped 7 of 9 items.",
    "{c} reported a login issue last month; closed as duplicate of ZD-{n}12.",
    "Pricing page copy review with {p}: tighten the enterprise section.",
    "{p} is out on Friday; {q} covers the support queue.",
    "Migration 00{n} applied cleanly in staging.",
    "Freight for the {c} pilot shipped on time last quarter.",
    "Weekly metrics: {n} new trials, churn flat, NPS 41.",
    "{c} wants SSO with Okta next quarter; no commitment yet.",
    "Board deck draft: slide {n} needs updated ARR numbers.",
]


def page(rnd, sentences):
    """A screenful of everyday text: several short paragraphs that mention the same people and customers."""
    out = []
    for _ in range(sentences):
        out.append(rnd.choice(NOISE_TEXT).format(p=rnd.choice(PEOPLE), q=rnd.choice(PEOPLE),
                                                 c=rnd.choice(CUSTOMERS), n=rnd.randint(10, 99)))
    return "\n\n".join(out)

def week_start(today=None):
    """Monday of the most recent full Monday–Friday week."""
    today = today or date.today()
    last_friday = today - timedelta(days=(today.weekday() - 4) % 7 or 7)
    return last_friday - timedelta(days=4)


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


def week(monday, per_day=250, seed=11):
    """Readings for each day from 09:00: pages of everyday text (about 1-4 KB each, like real readings),
    with each planted fact as one paragraph inside its own page."""
    rnd = random.Random(seed)
    days = []
    for d in range(5):
        day = monday + timedelta(days=d)
        start = datetime.combine(day, datetime.min.time()).astimezone().replace(hour=9)
        rows = []
        for i in range(per_day):
            bundle, app, titles = rnd.choice(NOISE_APPS)
            moment = start + timedelta(seconds=int(i * 32400 / per_day) + rnd.randint(0, 20))
            rows.append((moment, bundle, rnd.choice(titles), page(rnd, rnd.randint(12, 45))))
        for fd, clock, app, title, text in FACTS:
            if fd == d:
                h, m = map(int, clock.split(":"))
                bundle = {"Zoom": "us.zoom.xos", "Slack": "com.tinyspeck.slackmacgap", "Notion": "notion.id",
                          "Chrome": "com.google.Chrome", "Terminal": "com.apple.Terminal",
                          "Google Docs": "com.google.Chrome"}[app]
                rows.append((start.replace(hour=h, minute=m, second=5), bundle, title,
                             page(rnd, 10) + "\n\n" + text + "\n\n" + page(rnd, 10)))
        rows.sort(key=lambda r: r[0])
        days.append(rows)
    return days


def seed_taset(home, days):
    store = Store(home, WORKSPACE)
    recorder.configure(store, on=True, consent=recorder.scope_text(store))
    recorder.share(store, True, consent=recorder.SHARE_TEXT)
    total = 0
    for rows in days:
        readings = [Reading(bundle, title, activity.iso(moment), text, None, "simulated")
                    for moment, bundle, title, text in rows]
        clock = _Clock()
        session = ActivitySession(store, activity.ALL, activity.MAX_SECONDS, 10, _Replay(readings),
                                  clock=clock, sleep=clock.sleep, share=True)
        session.grant(session.scope_text())
        total += session.run()["observations"]
    store.db.close()
    return total


def write_files(folder, days):
    for rows in days:
        day = rows[0][0].date().isoformat()
        with open(Path(folder) / f"{day}.txt", "w", encoding="utf-8") as f:
            for moment, bundle, title, text in rows:
                f.write(f"=== {moment:%H:%M} | {activity.app_label(bundle)} | {title}\n{text}\n\n")


def score(question, answer):
    text = (answer or "").lower()
    hits = [any(alt in text for alt in group) for group in question["expect"]]
    wrong = any(bad in text for bad in question.get("reject", []))
    return {"correct": all(hits) and not wrong, "partial": sum(hits) / len(hits)}


def ask(arm, question, folder, home, model=None, sources=None):
    today = date.today()
    prompt = f"Today is {today:%A %d %B %Y}. {question['ask']}"
    system = INSTRUCTION + (" " + FILES_NOTE if arm == "files" else "")
    servers = {}
    if arm.startswith("taset"):
        # Each Taset arm runs from its own source tree, so a before/after comparison stays clean.
        servers["taset"] = {"command": sys.executable,
                            "args": ["-c", "from taset_neo.cli import main; main()", "--home", home,
                                     "--workspace", WORKSPACE, "mcp"],
                            "env": {"PYTHONPATH": str((sources or {}).get(arm, HERE.parents[1]))}}
    config = Path(folder).parent / f"mcp-{arm}.json"
    config.write_text(json.dumps({"mcpServers": servers}))
    tools = {"none": [], "files": ["Read", "Grep", "Glob"]}.get(arm, ["mcp__taset"])
    cmd = ["claude", "-p", prompt, "--output-format", "json", "--strict-mcp-config", "--mcp-config", str(config),
           "--setting-sources", "project", "--append-system-prompt", system, "--no-session-persistence",
           "--disallowedTools", "Bash", "Write", "Edit", "WebSearch", "WebFetch", "Skill", "Task", "Agent"]
    if tools:
        cmd += ["--allowedTools", *tools]
    if model:
        cmd += ["--model", model]
    started = time.monotonic()
    proc = subprocess.run(cmd, cwd=folder, capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)
    wall = time.monotonic() - started
    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"error": (proc.stderr or proc.stdout)[-400:], "wall_s": round(wall, 1)}
    answer = out.get("result", "")
    usage = out.get("usage") or {}
    return {
        "answer": answer, **score(question, answer), "wall_s": round(wall, 1),
        "duration_s": round((out.get("duration_ms") or 0) / 1000, 1), "turns": out.get("num_turns"),
        "cost_usd": out.get("total_cost_usd"),
        "input_tokens": (usage.get("input_tokens") or 0) + (usage.get("cache_read_input_tokens") or 0)
        + (usage.get("cache_creation_input_tokens") or 0),
        "output_tokens": usage.get("output_tokens"), "is_error": out.get("is_error"),
    }


def summarize(results):
    table = {}
    for arm, rows in results.items():
        ok = [r for r in rows if "error" not in r]
        n = max(1, len(ok))
        table[arm] = {
            "answered": len(ok), "correct": sum(r["correct"] for r in ok),
            "accuracy": round(sum(r["correct"] for r in ok) / n, 2),
            "avg_seconds": round(sum(r["duration_s"] for r in ok) / n, 1),
            "avg_turns": round(sum(r["turns"] or 0 for r in ok) / n, 1),
            "avg_cost_usd": round(sum(r["cost_usd"] or 0 for r in ok) / n, 4),
            "avg_input_tokens": round(sum(r["input_tokens"] for r in ok) / n),
            "errors": len(rows) - len(ok),
        }
    return table


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--arms", default="none,files,taset")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--per-day", type=int, default=250)
    ap.add_argument("--only", default="", help="comma-separated question ids")
    ap.add_argument("--model")
    ap.add_argument("--before", help="source folder of an earlier Taset (its neo/ dir), run as arm 'taset_before'")
    args = ap.parse_args()
    arms = args.arms.split(",")
    sources = {}
    if args.before:
        sources["taset_before"] = Path(args.before).resolve()
        arms.append("taset_before")
    questions = [q for q in QUESTIONS if not args.only or q["id"] in args.only.split(",")]
    root = Path(tempfile.mkdtemp(prefix="taset-bench-"))
    home = str(root / "home")
    days = week(week_start(), per_day=args.per_day)
    readings = seed_taset(home, days)
    folders = {}
    for arm in arms:
        folders[arm] = root / arm
        folders[arm].mkdir()
        if arm == "files":
            write_files(folders[arm], days)
    print(f"week of {week_start()}: {readings} readings saved by Taset, "
          f"{sum(len(r) for r in days)} lines in the export", flush=True)
    results = {arm: [] for arm in arms}
    for run in range(args.runs):
        for qi, q in enumerate(questions):
            turn = (qi + run) % len(arms)  # rotate who goes first, so cache warm-up is shared fairly
            for arm in arms[turn:] + arms[:turn]:
                r = ask(arm, q, str(folders[arm]), home, args.model, sources)
                r.update(question=q["id"], run=run)
                results[arm].append(r)
                mark = "ERR" if "error" in r else ("ok " if r["correct"] else "no ")
                print(f"{arm:6} {q['id']:9} {mark} {r.get('duration_s', '-')}s turns={r.get('turns')} "
                      f"${r.get('cost_usd')}", flush=True)
    report = {"week": week_start().isoformat(), "readings": readings, "summary": summarize(results),
              "results": results}
    Path(args.out).write_text(json.dumps(report, indent=1))
    print(json.dumps(report["summary"], indent=1))


if __name__ == "__main__":
    main()
