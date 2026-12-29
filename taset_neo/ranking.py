"""Which excerpts answer a question best, using only keyed word tags until the last step.

The database picks candidates by how rare their matching words are (so "Halcyon" counts for more than "what"),
one per distinct text. Those few are opened and scored with BM25, which also stops long pages from winning just
because they contain many everyday words. Where two excerpts match the same words equally well enough, the newer
one goes first: a changed fact should be found before the one it replaced. A page that differs from one already
listed only by a word or a number waits until every different excerpt has had its turn.
"""

import math
import re
from collections import Counter

from . import folding
from .common import words

CANDIDATES = 200
K1, B = 1.2, 0.75
TITLE = 0.5  # a word found in the meeting, window or file name instead of the text
ALIKE = 0.8  # share of words two excerpts have in common to count as versions of one page
CLOSE = 0.6  # an excerpt this near the best with the same words may be overtaken by a newer one


def best(store, tokens, access, allowed, join):
    """Rows (id, source, hits, changed), best first. ``access`` is the caller's SQL for what may be read."""
    db = store.db
    tags = {folding.word_tag(store, w): w for w in tokens}
    slots = ",".join("?" for _ in tags)
    total = db.execute("SELECT count(*) FROM passage").fetchone()[0]
    found = dict(db.execute(f"SELECT tag, count(*) FROM word WHERE tag IN ({slots}) GROUP BY tag", tuple(tags)).fetchall())
    if not found:
        return []
    weight = {tags[t]: math.log(1 + (total - n + 0.5) / (n + 0.5)) for t, n in found.items()}
    unseen = math.log(1 + (total + 0.5) / 0.5)  # a word no saved text has, though a title may
    values = ",".join("(?,?)" for _ in found)
    matched = f"""WITH weight(tag,w) AS (VALUES {values}),
        matched AS (SELECT t.passage, sum(weight.w) score FROM weight JOIN word t ON t.tag=weight.tag GROUP BY t.passage)"""
    weights = [x for t in found for x in (t, weight[tags[t]])]
    if join:  # a time range: look only at what happened in it
        rows = db.execute(
            f"""{matched} SELECT p.id, p.source, s.changed, m.score, s.rowid later, p.pos, max(p.rowid)
            FROM matched m JOIN span p ON p.passage=m.passage JOIN source s ON s.id=p.source
            LEFT JOIN applicability a ON a.span=p.id {join}
            WHERE {access} GROUP BY p.passage ORDER BY m.score DESC, changed DESC LIMIT {CANDIDATES}""",
            (*weights, *allowed)).fetchall()
    else:
        # A menu line can have thousands of copies. Later copies have higher row numbers, so the newest one that
        # may be read is found from the end of the index without visiting the rest.
        rows = []
        for (passage, _) in db.execute(f"{matched} SELECT passage, score FROM matched ORDER BY score DESC, passage DESC",
                                       weights).fetchall():
            row = db.execute(
                f"""SELECT p.id, p.source, s.changed, s.rowid later, p.pos FROM span p JOIN source s ON s.id=p.source
                LEFT JOIN applicability a ON a.span=p.id
                WHERE p.passage=? AND {access} ORDER BY p.rowid DESC LIMIT 1""", (passage, *allowed)).fetchone()
            if row:
                rows.append(row)
                if len(rows) == CANDIDATES:
                    break
    if not rows:
        return []
    usual = max(1.0, db.execute("SELECT count(*) FROM word").fetchone()[0] / total)
    scored = []
    for row in rows:
        body, metadata = db.execute("SELECT p.body, s.metadata FROM span p JOIN source s ON s.id=p.source WHERE p.id=?",
                                    (row["id"],)).fetchone()
        item = store.open(row["id"], body)
        counts = Counter(re.findall(r"[^\W_]+", item["text"].casefold()))
        title = words(" ".join(str(x or "") for x in (store.open(row["source"], metadata)["name"],
                                                      item.get("window_title"), item.get("locator"))))
        size = K1 * (1 - B + B * sum(counts.values()) / usual)
        match = frozenset(w for w in weight if counts[w])
        score = sum(weight[w] * counts[w] * (K1 + 1) / (counts[w] + size) for w in match)
        named = frozenset(w for w in tokens if w in title and w not in match)
        score += TITLE * sum(weight.get(w, unseen) for w in named)
        scored.append({"id": row["id"], "source": row["source"], "hits": len(match), "changed": (row["changed"], row["later"], -row["pos"]),
                       "score": score, "match": match | named, "words": frozenset(counts),
                       "heading": item["text"].strip().casefold() == str(item.get("window_title") or "").strip().casefold()})
    scored = _content_over_heading(scored)
    scored.sort(key=lambda r: (r["score"], r["changed"]), reverse=True)  # changed: time, then the order saved
    groups = {}
    for place, row in enumerate(scored):
        first = groups.setdefault(row["match"], (row["score"], []))
        if row["score"] >= CLOSE * first[0]:
            first[1].append(place)
    result = list(scored)
    for _, places in groups.values():
        for place, row in zip(places, sorted((scored[p] for p in places), key=lambda r: r["changed"], reverse=True)):
            result[place] = row
    return _varied(result)


def _content_over_heading(rows):
    """Search shows one excerpt per screen reading. When that would be the window's title, show the matching text
    under it instead: the title comes along with every excerpt anyway."""
    text = {}
    for row in rows:
        if not row["heading"] and row["score"] > text.get(row["source"], {"score": 0})["score"]:
            text[row["source"]] = row
    kept = []
    for row in rows:
        if row["heading"] and row["source"] in text:
            text[row["source"]]["score"] = max(row["score"], text[row["source"]]["score"])
        else:
            kept.append(row)
    return kept


def _varied(rows):
    """The same rows with later versions of an already listed page moved to the end, in order."""
    kept, later = [], []
    for place, row in enumerate(rows):
        mine = row["words"]
        alike = place < 60 and len(mine) >= 8 and any(len(mine & k) >= ALIKE * len(mine | k) for k in (r["words"] for r in kept))
        (later if alike else kept).append(row)
    return kept + later
