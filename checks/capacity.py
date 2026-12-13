"""Measure on-disk synthetic corpus capacity and real authorized search latency."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from statistics import quantiles
import tempfile
import time

from taset_neo.store import Store


def run(s, n, readers=1):
    began = time.perf_counter()
    for start in range(0, n, 100):
        spans = [
            {
                "locator": f"entry {i}",
                "text": f"ledger receipt warehouse{(i // 19) % 51} shipment{i} requires a signed handoff",
            }
            for i in range(start, min(start + 100, n))
        ]
        s.ingest(f"manifest {start}", spans, str(start), True)
    indexed = time.perf_counter() - began
    barrier = Barrier(readers, timeout=120)
    def read_batch(worker):
        db = Store(s.directory.parent, s.directory.name)
        try:
            barrier.wait()
            timings = []
            for i in range(60):
                k = (worker * 97 + i * 919) % n
                start = time.perf_counter()
                items = db.search(
                    f"warehouse{(k // 19) % 51} shipment{k}", agent=True, learn=False
                )["items"]
                assert f"shipment{k} " in items[0]["text"], items[0]
                timings.append((time.perf_counter() - start) * 1000)
            return timings
        finally:
            db.db.close()
    with ThreadPoolExecutor(max_workers=readers) as pool:
        timings = [t for batch in pool.map(read_batch, range(readers)) for t in batch]
    return {
        "spans": n,
        "concurrent_readers": readers,
        "queries": len(timings),
        "index_seconds": round(indexed, 2),
        "selective_p95_ms": round(quantiles(timings, n=20)[18], 2),
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--spans", type=int, default=100_000)
    p.add_argument("--readers", type=int, default=1)
    args = p.parse_args()
    if args.spans < 1 or not 1 <= args.readers <= 64:
        p.error("choose a positive span count and 1–64 readers")
    with tempfile.TemporaryDirectory() as tmp:
        s = Store(tmp, "capacity")
        try:
            print(json.dumps(run(s, args.spans, args.readers)))
        finally:
            s.db.close()
