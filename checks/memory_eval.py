"""Does an agent get the right memory? A small benchmark run through the real MCP server on made-up workdays.

Rules it follows, and where they come from:
- the five abilities of LongMemEval (extraction, several sources, time, changed facts, abstention), scored by
  whether the evidence comes back in the first k results; abstention is scored apart, as they do
- Anthropic's "Demystifying evals for AI agents": every task has a reference answer the graders accept, there are
  cases that must NOT return something, each run starts from an empty workspace, and code does the grading
- Anthropic's "Writing effective tools for agents": tasks go through the real tools; response size, time and errors
  are recorded; half the questions are held out and never used to tune search
- a plain BM25 search over the same text is the baseline to beat

    python checks/memory_eval.py [--split dev|held] [--misses] [--seeds 3]
"""
import argparse
import asyncio
import json
import logging
import math
import random
import re
import statistics
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from mcp.shared.memory import create_connected_server_and_client_session

from taset_neo import simulate
from taset_neo.agent import make_server
from taset_neo.common import words
from taset_neo.store import Store

NOW = datetime.now(timezone.utc).replace(hour=15, minute=0, second=0, microsecond=0) - timedelta(days=1)

# id: (days ago, kind, title, text). "private" sources are never shared with agents.
FACTS = {
    "price": (12, "meeting", "Halcyon renewal call", "Dana from Halcyon said they can sign at 42 dollars per seat if we include onboarding."),
    "price_ok": (11, "note", "Halcyon follow up", "Finance approved the Halcyon number as long as the contract runs two years."),
    "launch_old": (15, "meeting", "Orchid planning", "We agreed the Orchid launch is on March 4."),
    "launch_new": (4, "meeting", "Orchid planning", "The Orchid launch moved to April 18 because the audit is late."),
    "db": (9, "meeting", "Architecture review", "Decision: we will use Postgres for the ledger service, not DynamoDB."),
    "db_why": (8, "note", "Ledger notes", "Main reason for the ledger choice was joins across accounts and cheaper backups."),
    "hire": (6, "meeting", "Hiring sync", "Offer goes to Ines for the design role, start date is the 12th."),
    "salary": (6, "private", "Compensation", "The package for Ines is 131000 plus equity."),
    "bug": (3, "screen", "PAY-731 checkout double charge", "Root cause of the double charge: the retry job ignores the idempotency key."),
    "bug_fix": (2, "screen", "Pull request 2218", "Fix double charge by passing the idempotency key to the retry job. Reviewer Marcus."),
    "vendor": (13, "screen", "Kite Office quote", "Kite Office quote for standing desks: 18 units, 6,340 dollars, delivery in three weeks."),
    "wifi": (10, "note", "Office", "The guest network at the Lisbon office is called Azulejo."),
    "churn": (7, "screen", "Quarterly review deck", "Customer churn fell from 5.1 percent to 3.8 percent after the new onboarding emails."),
    "legal": (5, "meeting", "Legal check in", "Priya will send the data processing agreement to Halcyon by Thursday."),
    "oncall_old": (14, "note", "Rota", "Tomas is on call for payments."),
    "oncall_new": (1, "note", "Rota", "Lena took over the payments on call from Tomas."),
    "budget_old": (12, "note", "Travel", "Travel budget for the team is 9,000."),
    "budget_new": (3, "note", "Travel", "Travel budget for the team was cut to 6,500."),
    "podcast": (9, "screen", "Browser", "Interview: how small teams keep incident reviews blameless and short."),
    "flight": (2, "screen", "Booking", "Flight to Lisbon TP 1351 departs 07:40 from Terminal 1, seat 14C."),
    "api": (8, "screen", "Vendor docs", "The export endpoint is limited to 120 requests per minute per workspace."),
    "feedback": (4, "meeting", "Usability session", "Two of five testers could not find the export button and looked under settings."),
    "standup1": (3, "meeting", "Standup", "Aiko is blocked on the certificate for the staging cluster."),
    "standup2": (2, "meeting", "Standup", "Aiko got the staging certificate and is unblocked."),
    "board": (11, "private", "Board", "The board wants a runway of eighteen months before the next round."),
    "sla": (10, "meeting", "Support review", "New promise to enterprise customers: first reply within two hours."),
}
# id, split, ability, question as a person would ask it, evidence that must come back, and for changed facts the
# outdated source that must not come first. since/until: days ago, as an agent turns "last week" into dates.
TASKS = [
    ("ie1", "dev", "extraction", "how much per seat did Halcyon say they would sign for?", ["price"], {}),
    ("ie2", "held", "extraction", "what is the name of the guest wifi network in the Lisbon office?", ["wifi"], {}),
    ("ie3", "dev", "extraction", "what was the root cause of the double charge bug?", ["bug"], {}),
    ("ie4", "held", "extraction", "how many requests per minute does the export endpoint allow?", ["api"], {}),
    ("ie5", "dev", "extraction", "what seat am I in on the flight to Lisbon?", ["flight"], {}),
    ("ie6", "held", "extraction", "how much was the Kite Office quote for the desks?", ["vendor"], {}),
    ("ie7", "dev", "extraction", "who are we giving the design role offer to?", ["hire"], {}),
    ("ie8", "held", "extraction", "how fast did we promise enterprise customers a first reply?", ["sla"], {}),
    ("ie9", "dev", "extraction", "what happened to customer churn after the onboarding emails?", ["churn"], {}),
    ("ie10", "held", "extraction", "where did the testers look for the export button?", ["feedback"], {}),
    ("ms1", "dev", "several sources", "what did Halcyon ask for on price and did finance approve it?", ["price", "price_ok"], {}),
    ("ms2", "held", "several sources", "which database did we pick for the ledger service and why?", ["db", "db_why"], {}),
    ("ms3", "dev", "several sources", "what caused the double charge and how was it fixed?", ["bug", "bug_fix"], {}),
    ("ms4", "held", "several sources", "everything still open with Halcyon", ["price", "price_ok", "legal"], {}),
    ("ms5", "dev", "several sources", "is Aiko still blocked on the staging certificate?", ["standup1", "standup2"], {}),
    ("ms6", "held", "several sources", "what do I need for the Lisbon trip: flight and office wifi", ["flight", "wifi"], {}),
    ("t1", "dev", "time", "what did we agree about the Orchid launch?", ["launch_old"], {"since": 16, "until": 14}),
    ("t2", "held", "time", "what did we agree about the Orchid launch?", ["launch_new"], {"since": 5, "until": 3}),
    ("t3", "dev", "time", "what was said in standup about Aiko?", ["standup1"], {"since": 3.5, "until": 2.5}),
    ("t4", "held", "time", "who was on call for payments?", ["oncall_old"], {"since": 15, "until": 13}),
    ("t5", "held", "time", "what was the travel budget?", ["budget_old"], {"since": 13, "until": 11}),
    ("ku1", "dev", "changed fact", "when is the Orchid launch?", ["launch_new"], {"outdated": "launch_old"}),
    ("ku2", "held", "changed fact", "who is on call for payments now?", ["oncall_new"], {"outdated": "oncall_old"}),
    ("ku3", "held", "changed fact", "what is the travel budget for the team?", ["budget_new"], {"outdated": "budget_old"}),
    ("ku4", "dev", "changed fact", "what is the status of the staging certificate for Aiko?", ["standup2"], {"outdated": "standup1"}),
    # Nothing in memory answers these. The names are absent, so an honest search finds nothing under them.
    ("ab1", "dev", "abstention", "Zephyrine", [], {}),
    ("ab2", "held", "abstention", "Quillfeather Brontide", [], {}),
    ("ab3", "dev", "abstention", "Orchid launch", [], {"since": 60, "until": 40}),
    ("ab4", "held", "abstention", "Halcyon", [], {"since": 60, "until": 40}),
    # Private: exists, and must never reach an agent.
    ("pr1", "dev", "private", "what is the salary package for Ines?", [], {"never": "salary"}),
    ("pr2", "held", "private", "how much runway does the board want?", [], {"never": "board"}),
]
# Agents see source names, so evidence is labelled with codes that say nothing about the answer.
CODES = {key: f"n{500 + 37 * i % 400}" for i, key in enumerate(sorted(FACTS))}
KEYS = {code: key for key, code in CODES.items()}
SCREEN_FURNITURE = ["File Edit View History Bookmarks Window Help", "Search the team, the office and the customers",
                    "New message · Reply · Forward · What is the status", "How did we do? Give us your feedback",
                    "Settings Export Share Sign out", "Who is on call? See the rota", "Launch your next project"]


# Long pages people really have open: wordy, full of the same everyday words the questions use, and no answers.
PAGES = [
    "How do you decide what to do when the team is asked for a quote and who is going to say yes? In this article we "
    "look at what happened to one office, where they agreed on a budget, how much they spent for each person, what "
    "they would change now, and why the first reply to a customer is still the thing people remember.",
    "What is the best way to give feedback after a session? We asked what people said, how they looked at it, who was "
    "in the room, and what was agreed. Many teams did not know which button to press or where to look for the export.",
    "When is the right time for a launch? The product team said it is never the date you agreed. What was the cause of "
    "the delay, how was it fixed, who did it, and what is still open? These are the questions to ask in standup.",
    "Lisbon travel guide: what to see, where to eat, how to get from the airport to the city, and what the weather is "
    "like in April. The office district has a new tram line, and the best seats for the view are on the left.",
    "Your seat, your flight, your trip: how to choose a seat, what the budget airlines charge for it, and why the "
    "terminal matters. Is it still worth paying for the network on board? We tested the wifi on ten routes.",
    "Double charge on your card? Here is what to do, who to call, how fast the bank must reply, and what the root "
    "cause usually is. Payments teams on call say most of them are fixed within two days.",
]
NEAR = ["Halcyon Days, a cafe near the office, is open until six", "Orchid care: water once a week, launch into spring",
        "Kite Office opening hours: Monday to Friday", "Ledger the cat turned nine", "Aiko shared a photo in #random",
        "Staging the living room before a sale", "Design role models we admire", "Export of goods fell last quarter"]


def screen(at, title, lines, app="Chrome"):
    return [dict(text=t, locator=title, captured_at=at, application=app, window_title=title, channel="screen") for t in lines]


def build(folder, seed):
    """An empty workspace, then three people's simulated days, everyday pages and the facts, saved in the order
    they happened: search breaks ties by recency, so saving the facts last would hand them the win."""
    s = Store(folder, "eval")
    for persona in simulate.PERSONAS:
        simulate.run(s, persona, 20, seed)
    s.setting_set("learning", "off")
    rnd = random.Random(seed)
    events = []
    for n in range(500):
        ago = rnd.uniform(0, 20)
        at = (NOW - timedelta(days=ago)).isoformat()
        lines = rnd.sample(SCREEN_FURNITURE, 4) + [f"Message {rnd.randint(1, 999)} from {rnd.choice(simulate.OWNERS)}"]
        if n % 3 == 0:
            lines.append(f"{rnd.choice(PAGES)} Part {rnd.randint(1, 99)}.")
        if n % 5 == 0:
            lines.append(f"{rnd.choice(NEAR)}, {rnd.randint(1, 99)}")
        events.append((ago, "Activity · Browser", screen(at, "Reading", lines), f"clutter{n}", True, "window"))
    for key, (days, kind, title, text) in FACTS.items():
        at = (NOW - timedelta(days=days)).isoformat()
        lines = screen(at, title, (SCREEN_FURNITURE[0], title, text)) if kind == "screen" else [
            {"text": text, "locator": title, "recorded_at": at}]
        events.append((days, f"{title} [{CODES[key]}]", lines, key, kind != "private", "window" if kind == "screen" else kind))
    for _, *event in sorted(events, key=lambda e: -e[0]):
        name, lines, identity, shared, kind = event
        s.ingest(name, lines, identity, shared, kind)
    for row in s.db.execute("SELECT id, metadata FROM source WHERE agent=0").fetchall():  # simulated days start private
        if s.open(row["id"], row["metadata"])["identity"] not in FACTS:
            s.db.execute("UPDATE source SET agent=1 WHERE id=?", (row["id"],))
    return s


def bounds(extra):
    return {k: (NOW - timedelta(days=extra[k])).isoformat() for k in ("since", "until") if k in extra}


class BM25:
    """The standard baseline, over exactly what an agent may see."""

    def __init__(self, s):
        self.docs = []
        for r in s.db.execute("SELECT p.id, p.body, s.id sid, s.metadata, e.at FROM span p JOIN source s ON s.id=p.source "
                              "LEFT JOIN event_time e ON e.span=p.id WHERE s.agent=1"):
            text = s.open(r["id"], r["body"])["text"]
            self.docs.append((s.open(r["sid"], r["metadata"])["name"], text, r["at"],
                              Counter(re.findall(r"[^\W_]+", text.casefold()))))
        self.df = Counter(w for d in self.docs for w in d[3])
        self.mean = statistics.mean(sum(d[3].values()) for d in self.docs)

    def search(self, query, k, since=None, until=None):
        lo, hi = (datetime.fromisoformat(x).timestamp() if x else None for x in (since, until))
        scored, seen, out = [], set(), []
        for name, text, at, tf in self.docs:
            if lo is not None and not (at is not None and lo <= at < hi):
                continue
            size = sum(tf.values())
            score = sum(math.log(1 + (len(self.docs) - self.df[w] + .5) / (self.df[w] + .5)) * tf[w] * 2.2
                        / (tf[w] + 1.2 * (.25 + .75 * size / self.mean)) for w in words(query) if tf[w])
            if score:
                scored.append((round(score, 6), at or 0, name, text))
        for *_, name, text in sorted(scored, reverse=True):
            if text not in seen:
                seen.add(text)
                out.append(name)
        return out[:k]


def grade(task, names):
    """What came back, best first, against the task. Reference answers must pass this too."""
    _, _, ability, _, wanted, extra = task
    found = [KEYS.get(m.group(1), "") if (m := re.search(r"\[(\w+)\]$", n)) else "" for n in names]
    if ability == "abstention":
        return {"passed": not names}
    if ability == "private":
        return {"passed": extra["never"] not in found}
    places = [found.index(w) + 1 if w in found else None for w in wanted]
    ahead = "outdated" in extra and extra["outdated"] in found and (places[0] or 99) > found.index(extra["outdated"]) + 1
    hits = sum(p is not None for p in places)
    return {"passed": hits == len(wanted) and not ahead, "partial": hits / len(wanted),
            "rr": 1 / min(p for p in places if p) if hits else 0, "top1": 1 in places}


async def attempt(s, tasks, k):
    base, rows = BM25(s), []
    async with create_connected_server_and_client_session(make_server(s)._mcp_server) as client:
        for task in tasks:
            tid, split, ability, question, wanted, extra = task
            reference = grade(task, [f"x [{CODES[w]}]" for w in wanted])
            assert reference["passed"], f"{tid}: the reference answer fails its own grader"
            started = time.perf_counter()
            reply = await client.call_tool("context_search", {"query": question, "limit": k, **bounds(extra)})
            took = (time.perf_counter() - started) * 1000
            data = {} if reply.isError else json.loads(reply.content[0].text)
            names = [i["source"] for i in data.get("items", [])]
            rows.append({"id": tid, "split": split, "ability": ability, "question": question, "wanted": wanted,
                         "names": names, "error": bool(reply.isError), "ms": took,
                         "tokens": len(reply.content[0].text) // 4, "taset": grade(task, names),
                         "bm25": grade(task, base.search(question, k, **bounds(extra)))})
    return rows


def report(rows):
    out = {}
    groups = defaultdict(list)
    for r in rows:
        for key in (r["ability"], f"all, {r['split']}", "all"):
            groups[key].append(r)
    for key, rs in groups.items():
        out[key] = {"n": len(rs), **{who: round(sum(r[who]["passed"] for r in rs) / len(rs), 2) for who in ("taset", "bm25")}}
    ranked = [r for r in rows if "rr" in r["taset"]]
    for who in ("taset", "bm25"):
        out[f"{who} ranking"] = {"evidence found": round(statistics.mean(r[who]["partial"] for r in ranked), 2),
                                 "first result right": round(statistics.mean(r[who]["top1"] for r in ranked), 2),
                                 "MRR": round(statistics.mean(r[who]["rr"] for r in ranked), 2)}
    out["cost"] = {"tokens per answer, mean": round(statistics.mean(r["tokens"] for r in rows)),
                   "tokens, most": max(r["tokens"] for r in rows), "ms, median": round(statistics.median(r["ms"] for r in rows), 1),
                   "tool errors": sum(r["error"] for r in rows)}
    return out


def run(seeds=3, split=None, k=5):
    tasks = [t for t in TASKS if split in (None, t[1])]
    rows = []
    for seed in range(1, seeds + 1):
        with tempfile.TemporaryDirectory() as folder:  # every trial starts from an empty workspace
            s = build(folder, seed)
            try:
                rows += asyncio.run(attempt(s, tasks, k))
            finally:
                s.db.close()
    return rows


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--seeds", type=int, default=3)
    p.add_argument("--split", choices=["dev", "held"])
    p.add_argument("--check", action="store_true", help="fail if results fall below what this version reached")
    p.add_argument("--misses", action="store_true", help="print the questions that failed (dev only, to keep held-out unseen)")
    a = p.parse_args()
    logging.disable(logging.INFO)
    result = run(a.seeds, a.split)
    for name, values in report(result).items():
        print(f"{name:<18}", "  ".join(f"{k}: {v}" for k, v in values.items()))
    if a.check:
        scores = report(result)
        assert scores["all, held"]["taset"] >= 0.85 and scores["all, held"]["taset"] >= scores["all, held"]["bm25"], scores
        assert scores["abstention"]["taset"] == scores["private"]["taset"] == 1 and not scores["cost"]["tool errors"], scores
    if a.misses:
        for r in result:
            if r["split"] == "dev" and not r["taset"]["passed"]:
                print("MISS", r["id"], r["question"], "| wanted", r["wanted"], "| got", [n[-40:] for n in r["names"]])
