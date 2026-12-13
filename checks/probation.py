"""Seeded effect-ordering checks against the actual preview/approval store."""

import argparse
from pathlib import Path
import random
import tempfile
from unittest.mock import patch

from taset_neo import delivery, workflows
from taset_neo.store import Store


def exercise(s, trials, seed):
    rng = random.Random(seed)
    delivery.set_collection(s, "https://example.invalid/fixture/")
    counts = {
        "schedules": trials,
        "local_writes": 0,
        "remote_puts": 0,
        "uncertain_then_read": 0,
    }
    for i in range(trials):
        token = f"evidence{i}"
        receipt = s.ingest(token, [{"text": token, "locator": "line"}], token, True)
        remote = i % 2 == 1
        plan = workflows.preview(s, token, destination="webdav" if remote else "local")
        events = rng.sample(
            ["cancel", "approve", "recover", "revoke", "duplicate"], rng.randint(2, 5)
        )
        events.append("recover")
        approved = False
        puts = []
        ambiguous = rng.choice([True, False])

        def network(method, url, body=None, headers=None):
            if method == "PUT":
                assert (
                    approved
                    and url == plan["target"]
                    and headers["If-None-Match"] == "*"
                )
                puts.append(body)
                assert len(puts) == 1
                if ambiguous:
                    raise TimeoutError()
                return 201, b"", None
            assert method == "GET" and puts
            counts["uncertain_then_read"] += 1
            return 200, puts[0], None

        local = None if remote else Path(plan["target"])
        assert local is None or not local.exists()
        with patch("taset_neo.delivery.request", network):
            for event in events:
                state = workflows.inspect_run(s, plan["id"])["state"]
                if event in ("approve", "duplicate"):
                    if state == "ready":
                        approved = True
                    try:
                        workflows.approve(s, plan["id"], plan["digest"])
                    except ValueError:
                        assert state in (
                            "canceled",
                            "stale",
                            "uncertain",
                            "expired",
                            "conflict",
                        )
                elif event == "cancel" and state == "ready":
                    workflows.cancel(s, plan["id"])
                elif event == "recover":
                    workflows.recover(s)
                elif event == "revoke":
                    s.revise(receipt["source"], 1, agent=False)
                if local and local.exists():
                    assert approved and local.read_text() == plan["content"]
        counts["remote_puts"] += len(puts)
        counts["local_writes"] += int(local is not None and local.exists())
        s.delete(receipt["source"])
    return counts


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--schedules", type=int, default=1000)
    p.add_argument("--seed", type=int, default=119)
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        s = Store(tmp, "fixture")
        try:
            print(exercise(s, args.schedules, args.seed))
        finally:
            s.db.close()
