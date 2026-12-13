"""Bounded read-only preparation for a reviewed, discovered workflow."""

import difflib


def materialize(s, family):
    from .workflows import suggestions

    candidate = next((c for c in suggestions(s) if c["family"] == family), None)
    if not candidate:
        raise ValueError(
            "suggestion changed, was dismissed, or has lost supporting evidence"
        )
    refs = []
    body = [
        "# " + candidate["query"],
        "",
        "## Why this was suggested",
        candidate["proposal"],
    ]
    for obs in candidate["observations"][:3]:
        for field in ("citation", "next_citation"):
            if field in obs:
                e = s.evidence(obs[field])
                refs.append(e["citation"])
                body.append(f"- {obs['day']} · {e['source']} [{e['citation']}]")
    steps = []
    for label in candidate.get("stages", [candidate["query"]]):
        hits = s.search(label, limit=4, learn=False)["items"]
        # Instructions from earlier sessions explain the suggestion, while its
        # working material should preferentially come from independent sources.
        records = [e for e in hits if e["kind"] != "session"]
        body.extend(["", "## " + label])
        if not records:
            body.append(
                "No matching non-session evidence. Add or select the source before completing this step."
            )
            steps.append({"step": label, "result": "missing source", "citations": []})
            continue
        used = []
        if label.split()[0] in ("compare", "review") and len(records) > 1:
            a, b = records[:2]
            delta = difflib.unified_diff(
                a["text"].splitlines(),
                b["text"].splitlines(),
                fromfile=a["source"],
                tofile=b["source"],
                lineterm="",
            )
            body.extend(
                ["Comparison of the retrieved excerpts:", "", *list(delta)[:40]]
            )
        for e in records:
            used.append(e["citation"])
            body.extend(
                [
                    e["text"],
                    f"Source: {e['source']} · {e['locator']} [{e['citation']}]",
                    "",
                ]
            )
        refs.extend(used)
        steps.append(
            {"step": label, "result": "assembled cited material", "citations": used}
        )
    return "\n".join(body), list(dict.fromkeys(refs)), steps
