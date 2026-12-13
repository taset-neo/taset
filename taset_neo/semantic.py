"""Optional Mac-local sentence retrieval. Vectors are encrypted and tied to source revisions."""

import base64
import hashlib
import json
import math
import struct
import subprocess
from .mac_helpers import command
import sys
import time


def installed_embeddings(texts):
    if sys.platform != "darwin":
        raise ValueError(
            "semantic search requires the Apple English sentence model on macOS"
        )
    result = subprocess.run(
        command("embed"),
        input=json.dumps(texts),
        text=True,
        capture_output=True,
        timeout=90,
    )
    if result.returncode:
        raise ValueError(
            "local sentence model unavailable: " + result.stderr.strip()[-300:]
        )
    reply = json.loads(result.stdout)
    return "apple-english-" + str(reply["revision"]), reply["vectors"]


def initialize(s):
    s.db.executescript("""
        CREATE TABLE IF NOT EXISTS embedding(ref TEXT PRIMARY KEY REFERENCES span(id) ON DELETE CASCADE, model TEXT, body BLOB);
        CREATE TABLE IF NOT EXISTS embedding_bucket(bucket TEXT, ref TEXT REFERENCES embedding(ref) ON DELETE CASCADE, PRIMARY KEY(bucket,ref));
        CREATE INDEX IF NOT EXISTS embedding_bucket_ref ON embedding_bucket(ref);
    """)


def normalized(vector):
    if not vector or len(vector) > 4096:
        return None
    norm = math.sqrt(sum(x * x for x in vector))
    return [x / norm for x in vector] if norm and math.isfinite(norm) else None


from functools import lru_cache


@lru_cache(maxsize=192)
def plane(band, bit):
    seed = hashlib.sha256(f"neo-semantic-1/{band}/{bit}".encode()).digest()
    return struct.unpack(">16H", seed)


def buckets(s, vector, model, probe=False):
    # Random-hyperplane hashing with deterministic sparse planes, 24 bands of 8 bits.
    # HMAC keeps lookup keys specific to this workspace.
    result = []
    for band in range(24):
        bits = 0
        for bit in range(8):
            indices = plane(band, bit)
            score = sum(
                vector[a % len(vector)] - vector[b % len(vector)]
                for a, b in zip(indices[::2], indices[1::2])
            )
            bits = (bits << 1) | int(score >= 0)
        neighbors = [bits] + ([bits ^ (1 << n) for n in range(8)] if probe else [])
        result.extend(
            s.tag("vector-bucket", f"{model}/{band}/{neighbor}".encode())
            for neighbor in neighbors
        )
    return result


def build(s, encode=installed_embeddings):
    initialize(s)
    generation = s.setting("semantic_generation", "0")
    cursor = ""
    indexed = skipped = 0
    model, _ = encode([])
    while True:
        rows = s.db.execute(
            """SELECT p.id,p.body FROM span p LEFT JOIN embedding e ON e.ref=p.id
            WHERE p.id>? AND (e.ref IS NULL OR e.model!=?) ORDER BY p.id LIMIT 128""",
            (cursor, model),
        ).fetchall()
        if not rows:
            break
        cursor = rows[-1]["id"]
        batch_model, raw = encode(
            [s.open(r["id"], r["body"])["text"][:12000] for r in rows]
        )
        if batch_model != model or len(raw) != len(rows):
            raise ValueError(
                "local embedding model changed during indexing; rerun the build"
            )
        with s.tx():
            if s.setting("semantic_generation", "0") != generation:
                raise ValueError("index build canceled")
            for r, value in zip(rows, raw):
                ref = r["id"]
                if not s.db.execute("SELECT 1 FROM span WHERE id=?", (ref,)).fetchone():
                    continue
                vec = normalized(value)
                if not vec:
                    skipped += 1
                    continue
                packed = base64.b64encode(struct.pack(f"<{len(vec)}f", *vec)).decode()
                s.db.execute("DELETE FROM embedding WHERE ref=?", (ref,))
                s.db.execute(
                    "INSERT INTO embedding VALUES(?,?,?)",
                    (ref, model, s.seal(ref, packed)),
                )
                s.db.executemany(
                    "INSERT INTO embedding_bucket VALUES(?,?)",
                    ((b, ref) for b in buckets(s, vec, model)),
                )
                indexed += 1
    with s.tx():
        if s.setting("semantic_generation", "0") != generation:
            raise ValueError("index build canceled")
        s.setting_set("semantic_model", model)
    return {"model": model, "newly_indexed": indexed, "unavailable": skipped}


def search(
    s,
    query,
    limit=5,
    *,
    agent=False,
    task="",
    since=None,
    until=None,
    encode=installed_embeddings,
):
    from .chronology import instant

    start, end = instant(since), instant(until)
    if start is not None and end is not None and start >= end:
        raise ValueError("since must precede until")
    if not s.setting("semantic_model"):
        raise ValueError("build the local semantic index first")
    if not query.strip() or len(query) > 2000 or not 1 <= limit <= 20:
        raise ValueError("invalid semantic query or limit")
    model, values = encode([query])
    if s.setting("semantic_model") != model:
        raise ValueError("local model changed; rebuild the semantic index")
    vector = normalized(values[0])
    if not vector:
        return {"status": "insufficient", "items": []}
    keys = buckets(s, vector, model, probe=True)
    slots = ",".join("?" for _ in keys)
    with s.tx(read_only=True):
        rows = s.db.execute(
            f"""SELECT e.ref,e.body,count(*) hits FROM embedding_bucket b
            JOIN embedding e ON e.ref=b.ref JOIN span p ON p.id=e.ref JOIN source src ON src.id=p.source
            LEFT JOIN applicability a ON a.span=p.id LEFT JOIN event_time t ON t.span=p.id
            WHERE b.bucket IN ({slots}) AND e.model=? AND (?=0 OR src.agent=1)
            AND (a.task IS NULL OR a.task=?) AND (a.expires IS NULL OR a.expires>?)
            AND (? IS NULL OR t.at>=?) AND (? IS NULL OR t.at<?)
            GROUP BY e.ref ORDER BY hits DESC,e.ref LIMIT 300""",
            (
                *keys,
                model,
                int(agent),
                s.tag("task", task.casefold().encode()),
                time.time(),
                start,
                start,
                end,
                end,
            ),
        )
        scored = []
        for row in rows:
            data = base64.b64decode(s.open(row["ref"], row["body"]))
            if len(data) != len(vector) * 4:
                continue
            candidate = struct.unpack(f"<{len(vector)}f", data)
            similarity = sum(a * b for a, b in zip(candidate, vector))
            if similarity >= 0.35:
                scored.append((similarity, row["ref"]))
        items = []
        for score, ref in sorted(scored, reverse=True)[:limit]:
            items.append(
                {**s.evidence(ref, agent, task), "similarity": round(score, 4)}
            )
    return {
        "status": "matches" if items else "insufficient",
        "items": items,
        "model": model,
    }


def disable(s):
    initialize(s)
    with s.tx():
        s.setting_set(
            "semantic_generation", str(int(s.setting("semantic_generation", "0")) + 1)
        )
        s.db.execute("DELETE FROM embedding")
        s.setting_set("semantic_model", "")
    s.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return {"disabled": True}
