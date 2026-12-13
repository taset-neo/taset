"""Owner-labeled examples bound to exact evidence revisions; no authority to act."""
from . import traces
from .privacy import scrub
from .common import uid


def register(sub):
    commands = sub.add_parser("decisions").add_subparsers(dest="decision_op", required=True)
    label = commands.add_parser("label", help="record your reviewed outcome against an exact citation")
    label.add_argument("task")
    label.add_argument("citation")
    label.add_argument("outcome")
    label.add_argument("--split", required=True, choices=["training", "held-out"])
    for name in ("evaluate", "suggest"):
        p = commands.add_parser(name)
        p.add_argument("task")
        if name == "suggest":
            p.add_argument("text")


def initialize(store):
    store.db.execute("""CREATE TABLE IF NOT EXISTS reviewed_decision (
        task TEXT NOT NULL, ref TEXT NOT NULL REFERENCES span(id) ON DELETE CASCADE,
        data BLOB NOT NULL, PRIMARY KEY(task,ref))""")


def task_key(store, name):
    if not name.strip() or len(name) > 200:
        raise ValueError("enter a task of 1–200 characters")
    return store.tag("reviewed-decision", name.strip().casefold().encode())


def label(store, task, ref, outcome, split):
    if split not in ("training", "held-out") or not outcome.strip() or len(outcome) > 64:
        raise ValueError("choose a split and a short outcome")
    key = task_key(store, task)
    with store.tx():
        initialize(store)
        store.evidence(ref, task=task)
        store.db.execute("INSERT INTO reviewed_decision VALUES(?,?,?) ON CONFLICT(task,ref) DO UPDATE SET data=excluded.data",
                         (key, ref, store.seal(key + ref, {"label": scrub(outcome.strip()), "split": split})))
    return {"citation": ref, "split": split, "outcome": scrub(outcome.strip())}


def examples(store, task):
    key = task_key(store, task)
    initialize(store)
    positive, held = [], []
    for row in store.db.execute("SELECT ref,data FROM reviewed_decision WHERE task=? ORDER BY ref LIMIT 1001", (key,)):
        ref = row["ref"]
        try:
            text = store.evidence(ref, task=task)["text"]
        except ValueError:
            continue
        data = store.open(key + ref, row["data"])
        partition = positive if data["split"] == "training" else held
        partition.append({"id": ref, "text": text, "label": data["label"], "approved": True})
        if len(partition) > 500:
            raise ValueError("at most 500 current examples per split")
    return positive, held


def evaluate(store, task):
    with store.tx():
        train, held = examples(store, task)
        if len({e["label"] for e in train}) < 2:
            raise ValueError("review at least two distinct training outcomes before evaluation")
        common_sources = {x["id"].split(".")[0] for x in train} & {x["id"].split(".")[0] for x in held}
        if common_sources:
            raise ValueError("hold out entire sources; the same source appears in both splits")
        return traces.compare({"schema": traces.EPISODES_SCHEMA, "version": 1, "positive": train, "held_out": held})


def suggest(store, task, text):
    if not text.strip() or len(text) > 4000:
        raise ValueError("enter 1–4000 characters of decision context")
    with store.tx():
        train, _ = examples(store, task)
        if len({e["label"] for e in train}) < 2:
            return {"label": None, "reason": "review at least two distinct training outcomes"}
        return traces.predict(train, [{"id": uid(), "text": text}])[0]


def dispatch(store, args):
    if args.decision_op == "label":
        return label(store, args.task, args.citation, args.outcome, args.split)
    if args.decision_op == "suggest":
        return suggest(store, args.task, args.text)
    return evaluate(store, args.task)
