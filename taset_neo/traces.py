"""Owner-approved trace sharing: explicit citations out, untrusted private evidence in.

Export is two steps. `preview` builds the payload and its digest without writing
anything; `export` rebuilds the payload and publishes it only when the owner's
digest still matches, creating the file exclusively. `import_trace` validates
schema and integrity, then stores the observations as a private (never
agent-shared) source carrying provenance. Nothing inside a trace is an
instruction or an authorization. `compare` scores a simple evidence-backed
predictor on held-out episodes whose labels it never sees.
"""

import hashlib
import hmac
import json
import os
import re
import stat
import time
from pathlib import Path

from . import chronology, filesystem
from .common import canonical, words
from .privacy import scrub

SCHEMA = "taset.trace"
VERSION = 1
EPISODES_SCHEMA = "taset.episodes"
MAX_CITATIONS = 100
MAX_TEXT = 4000
MAX_FILE = 2_000_000
CITATION = re.compile(r"[0-9a-f]{32}\.[0-9]{1,9}\.[0-9]{1,9}")
OBSERVATION_ID = re.compile(r"o[0-9]{1,4}")
# The only span fields that may leave the workspace. Source names, paths and
# every other metadata field are deliberately absent.
ALLOWED = {"text": MAX_TEXT, "locator": 200, "task": 200, "claim": 400}
TOP_KEYS = {"schema", "version", "purpose", "observations", "integrity"}
OBSERVATION_KEYS = {"id", "kind", "text", "locator", "recorded_at", "task", "claim"}


def digest_of(body):
    return hashlib.sha256(canonical(body)).hexdigest()


def _purpose(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("state the purpose of this export")
    value = scrub(value.strip())
    if len(value) > 300:
        raise ValueError("purpose exceeds 300 characters")
    return value


def _citations(values):
    if not isinstance(values, (list, tuple)) or not values:
        raise ValueError("select at least one citation")
    unique = list(dict.fromkeys(values))
    if len(unique) > MAX_CITATIONS:
        raise ValueError(f"select at most {MAX_CITATIONS} citations")
    for ref in unique:
        if not isinstance(ref, str) or not CITATION.fullmatch(ref):
            raise ValueError("invalid citation")
    return unique


def _selected_span(store, ref):
    row = store.db.execute(
        """SELECT p.body,s.id,s.version,a.expires FROM span p JOIN source s ON s.id=p.source
        LEFT JOIN applicability a ON a.span=p.id WHERE p.id=?""",
        (ref,),
    ).fetchone()
    if not row or row["id"] + "." + str(row["version"]) != ref.rsplit(".", 1)[0]:
        raise ValueError("citation unavailable")
    if row["expires"] is not None and row["expires"] <= time.time():
        raise ValueError("citation unavailable")
    return store.open(ref, row["body"])


def build(store, citations, purpose):
    """Return the exact payload an export would publish. Reads only selected spans."""
    purpose = _purpose(purpose)
    observations = []
    for ref in _citations(citations):
        span = _selected_span(store, ref)
        item = {"id": f"o{len(observations) + 1}", "kind": "observation"}
        for field, limit in ALLOWED.items():
            value = span.get(field)
            if value is None or value == "":
                continue
            if not isinstance(value, str):
                raise ValueError("selected evidence has an unsupported field type")
            value = scrub(value)
            if len(value) > limit:
                raise ValueError(f"{field} too long to share; revise the evidence")
            item[field] = value
        if not item.get("text", "").strip():
            raise ValueError("selected evidence has no shareable text")
        stamp = span.get("recorded_at") or span.get("captured_at")
        if isinstance(stamp, str):
            try:
                if chronology.instant(stamp) is not None:
                    item["recorded_at"] = stamp
            except (ValueError, OverflowError):
                pass
        observations.append(item)
    return {
        "schema": SCHEMA,
        "version": VERSION,
        "purpose": purpose,
        "observations": observations,
    }


def preview(store, citations, purpose):
    with store.tx(read_only=True):
        body = build(store, citations, purpose)
        return {"payload": body, "digest": digest_of(body)}


def export(store, citations, purpose, digest, output):
    """Publish a previewed payload; the matching digest is the owner's approval."""
    with store.tx():
        return _publish(build(store, citations, purpose), digest, output)


def _publish(body, digest, output):
    actual = digest_of(body)
    if not isinstance(digest, str) or not hmac.compare_digest(actual, digest):
        raise ValueError("digest does not match the current preview; preview again")
    target = Path(output).expanduser()
    filesystem.reject_reparse_chain(target.parent)
    if not target.parent.is_dir():
        raise ValueError("output folder does not exist")
    document = {**body, "integrity": {"algorithm": "sha256", "digest": actual}}
    data = json.dumps(document, ensure_ascii=False, indent=2).encode() + b"\n"
    with filesystem.staged_path(target.parent) as stage:
        with open(stage, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        filesystem.publish(stage, target)  # link/no-replace: fails if target exists
    return {
        "path": str(target),
        "digest": actual,
        "observations": len(body["observations"]),
    }


def _read(path):
    path = Path(path).expanduser()
    filesystem.reject_reparse_chain(path)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("select a regular file")
        if info.st_size > MAX_FILE:
            raise ValueError("file too large")
        raw = handle.read(MAX_FILE + 1)
    if len(raw) > MAX_FILE:
        raise ValueError("file too large")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("not a valid JSON file") from None


def validate(document):
    """Check schema and integrity. Unknown keys are rejected, never interpreted."""
    if not isinstance(document, dict) or set(document) != TOP_KEYS:
        raise ValueError("not a Tacet trace")
    if document["schema"] != SCHEMA or document["version"] != VERSION:
        raise ValueError("unsupported trace schema or version")
    integrity = document["integrity"]
    if (
        not isinstance(integrity, dict)
        or set(integrity) != {"algorithm", "digest"}
        or integrity["algorithm"] != "sha256"
        or not isinstance(integrity["digest"], str)
    ):
        raise ValueError("invalid integrity block")
    purpose = document["purpose"]
    if not isinstance(purpose, str) or not purpose.strip() or len(purpose) > 300:
        raise ValueError("invalid purpose")
    observations = document["observations"]
    if (
        not isinstance(observations, list)
        or not 1 <= len(observations) <= MAX_CITATIONS
    ):
        raise ValueError("invalid observations")
    seen = set()
    for item in observations:
        if not isinstance(item, dict) or not set(item) <= OBSERVATION_KEYS:
            raise ValueError("unexpected field in observation")
        if not isinstance(item.get("id"), str) or not OBSERVATION_ID.fullmatch(item["id"]):
            raise ValueError("invalid observation id")
        if item["id"] in seen:
            raise ValueError("duplicate observation id")
        seen.add(item["id"])
        if item.get("kind") != "observation":
            raise ValueError("invalid observation kind")
        for field, limit in ALLOWED.items():
            value = item.get(field)
            if value is not None and (not isinstance(value, str) or len(value) > limit):
                raise ValueError(f"invalid {field}")
        if not isinstance(item.get("text"), str) or not item["text"].strip():
            raise ValueError("observation has no text")
        if "recorded_at" in item:
            if not isinstance(item["recorded_at"], str):
                raise ValueError("invalid recorded_at")
            chronology.instant(item["recorded_at"])
    body = {k: document[k] for k in TOP_KEYS - {"integrity"}}
    actual = digest_of(body)
    if not hmac.compare_digest(actual, integrity["digest"]):
        raise ValueError("integrity check failed; the trace was altered")
    return body, actual


def import_trace(store, path, reimport_deleted=False):
    """Store observations as a private source. Never agent-shared, never obeyed."""
    body, digest = validate(_read(path))
    spans = []
    for item in body["observations"]:
        span = {
            "text": item["text"],
            "locator": item.get("locator") or f"trace observation {item['id']}",
            "trust": "untrusted_import",
            "provenance": {
                "origin": "imported_trace",
                "trace_digest": digest,
                "observation": item["id"],
                "purpose": body["purpose"],
            },
        }
        for field in ("recorded_at", "task", "claim"):
            if item.get(field):
                span[field] = item[field]
        spans.append(span)
    result = store_trace(store, digest, spans, reimport_deleted)
    return {**result, "trace_digest": digest, "private": not result.get("shared", False)}


def store_trace(store, digest, spans, restore):
    """Preserve recipient edits, existing decisions, and grants on repeated deliveries."""
    identity = "trace:" + digest
    with store.tx():
        if store.setting("capture", "on") != "on":
            raise ValueError("imports paused")
        old = store.db.execute("SELECT id,version,agent FROM source WHERE ident=?",
                               (store.tag("identity", identity.encode()),)).fetchone()
        if old:
            return {"source": old["id"], "revision": old["version"], "unchanged": True, "shared": bool(old["agent"])}
        return store.ingest(f"imported trace {digest[:12]}", spans, identity,
                            agent=False, kind="trace", restore=restore)


# --- Held-out comparison -------------------------------------------------

STOP = {"a", "an", "the", "is", "of", "to", "in", "on", "and", "for", "it", "this", "that"}
MIN_SIMILARITY = 0.25
MIN_MARGIN = 0.05


def _terms(text):
    return words(text) - STOP


def _episodes(values, name):
    if not isinstance(values, list) or not values or len(values) > 500:
        raise ValueError(f"{name} needs 1–500 episodes")
    out = []
    for item in values:
        if not isinstance(item, dict) or set(item) - {"id", "text", "label", "approved"}:
            raise ValueError(f"invalid {name} episode")
        if item.get("approved") is not True:
            raise ValueError(f"every {name} episode must be explicitly approved")
        for field, limit in (("id", 64), ("text", MAX_TEXT), ("label", 64)):
            value = item.get(field)
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError(f"invalid {field} in {name}")
        out.append({"id": item["id"], "text": item["text"], "label": item["label"]})
    if len({e["id"] for e in out}) != len(out):
        raise ValueError(f"duplicate id in {name}")
    return out


def predict(training, questions):
    """Predict from training evidence. `questions` carry only id and text: no labels."""
    prepared = [(e, _terms(e["text"])) for e in training]
    results = []
    for question in questions:
        terms = _terms(question["text"])
        best = {}
        for episode, other in prepared:
            union = terms | other
            score = len(terms & other) / len(union) if union else 0.0
            if episode["label"] not in best or score > best[episode["label"]][0]:
                best[episode["label"]] = (score, episode, sorted(terms & other))
        ranked = sorted(best.values(), key=lambda b: (-b[0], b[1]["id"]))
        top = ranked[0]
        margin = top[0] - (ranked[1][0] if len(ranked) > 1 else 0.0)
        entry = {"id": question["id"], "score": round(top[0], 4)}
        if top[0] < MIN_SIMILARITY:
            entry.update(label=None, reason="no sufficiently similar evidence")
        elif margin < MIN_MARGIN:
            entry.update(label=None, reason="evidence is ambiguous between labels")
        else:
            entry.update(
                label=top[1]["label"],
                evidence=top[1]["id"],
                shared_terms=top[2][:12],
            )
        results.append(entry)
    return results


def compare(document):
    """Learn only from approved positive episodes; score on approved held-out ones."""
    if (
        not isinstance(document, dict)
        or set(document) != {"schema", "version", "positive", "held_out"}
        or document["schema"] != EPISODES_SCHEMA
        or document["version"] != VERSION
    ):
        raise ValueError("not a Tacet episodes file")
    training = _episodes(document["positive"], "positive")
    held = _episodes(document["held_out"], "held_out")
    known = {" ".join(sorted(_terms(e["text"]))) for e in training}
    ids = {e["id"] for e in training}
    for episode in held:
        if episode["id"] in ids or " ".join(sorted(_terms(episode["text"]))) in known:
            raise ValueError("held-out episode overlaps the training evidence")
    # Labels are withheld from the predictor and predictions are frozen and
    # hashed before any held-out label is looked at.
    predictions = predict(training, [{"id": e["id"], "text": e["text"]} for e in held])
    frozen = digest_of(predictions)
    actual = {e["id"]: e["label"] for e in held}
    errors, abstained, correct = [], [], 0
    for item in predictions:
        truth = actual[item["id"]]
        if item["label"] is None:
            abstained.append({"id": item["id"], "actual": truth, "reason": item["reason"]})
        elif item["label"] == truth:
            correct += 1
        else:
            errors.append(
                {
                    "id": item["id"],
                    "predicted": item["label"],
                    "actual": truth,
                    "evidence": item["evidence"],
                    "shared_terms": item["shared_terms"],
                }
            )
    answered = correct + len(errors)
    return {
        "training": len(training),
        "held_out": len(held),
        "answered": answered,
        "correct": correct,
        "wrong": len(errors),
        "abstained": len(abstained),
        "coverage": round(answered / len(held), 4),
        "accuracy_when_answered": round(correct / answered, 4) if answered else None,
        "predictions_digest": frozen,
        "predictions": predictions,
        "errors": errors,
        "abstentions": abstained,
    }


# --- CLI -------------------------------------------------------------------


def register(subparsers):
    p = subparsers.add_parser(
        "trace", help="share selected evidence as a versioned trace, or import one"
    )
    ops = p.add_subparsers(dest="action", required=True)
    for name in ("preview", "export"):
        cmd = ops.add_parser(name)
        cmd.add_argument("citations", nargs="+")
        cmd.add_argument("--purpose", required=True)
        if name == "export":
            cmd.add_argument("--digest", required=True)
            cmd.add_argument("--output", required=True)
    imp = ops.add_parser("import")
    imp.add_argument("path")
    imp.add_argument("--reimport-deleted", action="store_true")
    ops.add_parser("compare").add_argument("path")


def dispatch(store, args):
    if args.action == "preview":
        return preview(store, args.citations, args.purpose)
    if args.action == "export":
        return export(store, args.citations, args.purpose, args.digest, args.output)
    if args.action == "import":
        if store.setting("capture", "on") != "on":
            raise ValueError("imports paused")
        return import_trace(store, args.path, args.reimport_deleted)
    if args.action == "compare":
        return compare(_read(args.path))
    raise ValueError("unknown trace action")
