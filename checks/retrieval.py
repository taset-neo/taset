"""Reproducible identity, isolation, freshness and abstention checks on synthetic histories."""

import argparse
import json
import statistics
import tempfile
import time

from taset_neo.store import Store


def measure(s, histories):
    fields = ("owner", "deadline", "warehouse", "currency", "approval", "retention")
    labels = []
    for n in range(histories):
        project = f"cedar{n:04}"
        for field in fields:
            identity = f"{project}-{field}"

            def span(version):
                return [
                    {
                        "text": f"{project} {field} decision {version}",
                        "locator": "decision log",
                    }
                ]

            s.ingest(identity, span("oldvalue"), identity, True)
            s.ingest(identity, span("currentvalue"), identity, True)
            labels.append((f"what is the {field} for {project}", identity))
        s.ingest(
            project,
            [{"text": f"{project} privatecanary{n}", "locator": "private"}],
            project,
            False,
        )
        labels.extend([(f"privatecanary{n}", None), (f"unrecorded{n}", None)])
        labels.extend(
            [
                (f"{project} owner", f"{project}-owner"),
                (f"{project} approval", f"{project}-approval"),
            ]
        )
    hits = abstain = leaks = stale = answerable = 0
    times = []
    for query, expected in labels:
        start = time.perf_counter()
        packet = s.search(query, agent=True, learn=False)
        times.append((time.perf_counter() - start) * 1000)
        entries = packet["items"]
        leaks += sum("privatecanary" in e["text"] for e in entries)
        stale += sum("oldvalue" in e["text"] for e in entries)
        if expected:
            answerable += 1
            hits += expected in {e["source"] for e in entries}
        else:
            abstain += packet["status"] == "insufficient"
    return {
        "histories": histories,
        "queries": len(labels),
        "correct_source_at_5": [hits, answerable],
        "correct_abstention": [abstain, len(labels) - answerable],
        "private_leaks": leaks,
        "stale_spans": stale,
        "p95_ms": round(statistics.quantiles(times, n=20)[18], 2),
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--histories", type=int, default=30)
    a = p.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        s = Store(folder, "evaluation")
        try:
            result = measure(s, a.histories)
        finally:
            s.db.close()
    print(json.dumps(result, indent=2))
    assert result["correct_source_at_5"][0] == result["correct_source_at_5"][1]
    assert result["correct_abstention"][0] == result["correct_abstention"][1]
    assert result["private_leaks"] == result["stale_spans"] == 0
