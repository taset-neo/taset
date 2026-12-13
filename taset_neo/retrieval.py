"""Fuse independent search formulations while retaining verified source citations."""


def context_packet(
    store, queries, limit=5, *, agent=False, task="", since=None, until=None, channel=None
):
    if (
        not isinstance(queries, list)
        or not 1 <= len(queries) <= 5
        or not 1 <= limit <= 20
    ):
        raise ValueError("provide 1–5 query formulations and a result limit of 1–20")
    if any(not isinstance(q, str) or not q.strip() for q in queries):
        raise ValueError("each search formulation must contain text")
    queries = list(dict.fromkeys(q.strip().casefold() for q in queries))
    scores, evidence = {}, {}
    disputed = False
    # One snapshot holds all authorization checks across the request.
    with store.tx(read_only=True):
        for q in queries:
            packet = store.search(
                q,
                limit=limit,
                learn=False,
                agent=agent,
                task=task,
                since=since,
                until=until,
                channel=channel or None,
            )
            disputed |= packet["status"] == "disputed"
            for rank, item in enumerate(packet["items"], 1):
                ref = item["citation"]
                scores[ref] = scores.get(ref, 0.0) + 1 / (60 + rank)
                evidence[ref] = item
        refs = sorted(scores, key=lambda ref: -scores[ref])
        items = []
        seen = set()
        for ref in refs:
            item = evidence[ref]
            key = item["text"].strip().casefold()
            if key not in seen:
                seen.add(key)
                items.append(item)
            if len(items) == limit:
                break
        claims = {}
        for item in evidence.values():
            if item.get("claim"):
                claims.setdefault(
                    (item["claim"].casefold(), item.get("task", "").casefold()), set()
                ).add(item["text"].casefold())
        disputed |= any(len(values) > 1 for values in claims.values())
    return {
        "status": "disputed" if disputed else ("matches" if items else "insufficient"),
        "items": items,
        "formulations_searched": len(queries),
    }
