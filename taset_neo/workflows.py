"""Learn from successful lookups, prepare cited briefs, publish reviewed files."""

import hashlib
import os
import time
from collections import defaultdict
from datetime import UTC, datetime

from . import filesystem, patterns
from .common import canonical, uid, words


def initialize(s):
    s.db.executescript("""
    CREATE TABLE IF NOT EXISTS lookup(
      family TEXT, day TEXT, source TEXT REFERENCES source ON DELETE CASCADE,
      ref TEXT REFERENCES span ON DELETE CASCADE, query BLOB, PRIMARY KEY(family,day,source));
    CREATE TABLE IF NOT EXISTS muted(family TEXT PRIMARY KEY,until REAL);
    CREATE TABLE IF NOT EXISTS run(
      id TEXT PRIMARY KEY,state TEXT,expires REAL,plan BLOB,digest TEXT,created REAL);
    CREATE TABLE IF NOT EXISTS approval(run TEXT PRIMARY KEY REFERENCES run ON DELETE CASCADE,
      digest TEXT NOT NULL, approved_at REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS local_receipt(run TEXT PRIMARY KEY REFERENCES run ON DELETE CASCADE,receipt BLOB NOT NULL);
    CREATE TABLE IF NOT EXISTS delivery(run TEXT PRIMARY KEY REFERENCES run ON DELETE CASCADE,receipt BLOB NOT NULL);
    CREATE TABLE IF NOT EXISTS dependency(
      run TEXT REFERENCES run ON DELETE CASCADE,ref TEXT REFERENCES span ON DELETE CASCADE,
      PRIMARY KEY(run,ref));
    CREATE TRIGGER IF NOT EXISTS purge_pending_run BEFORE DELETE ON dependency
      BEGIN UPDATE run SET state='uncertain',plan=NULL WHERE id=OLD.run AND state IN ('approved','dispatching'); END;
    CREATE TRIGGER IF NOT EXISTS invalidate_run BEFORE DELETE ON dependency
      BEGIN UPDATE run SET state='stale',plan=NULL WHERE id=OLD.run AND state='ready'; END;
    """)
    from .automations import initialize as automation_tables

    automation_tables(s)


def remember(s, query, items, when=None):
    if not items or s.setting("learning") != "on":
        return
    family = s.tag("workflow", canonical(sorted(words(query))))
    day = (
        datetime.fromtimestamp(when if when is not None else time.time(), UTC)
        .date()
        .isoformat()
    )
    ref = items[0]["citation"]
    s.db.execute(
        "INSERT OR IGNORE INTO lookup VALUES(?,?,?,?,?)",
        (family, day, ref.split(".")[0], ref, s.seal(family, query)),
    )


def suggestions(s, reviewed=True, include_withheld=False):
    """Candidates from repeated lookups and sequences, each passed through the safety review."""
    if s.setting("learning") != "on":
        return []
    groups = defaultdict(list)
    for row in s.db.execute(
        """SELECT l.* FROM lookup l LEFT JOIN muted m USING(family)
        WHERE m.until IS NULL OR m.until<? ORDER BY day DESC""",
        (time.time(),),
    ):
        groups[row["family"]].append(row)
    result = []
    for family, rows in groups.items():
        days = {r["day"] for r in rows}
        sources = {r["source"] for r in rows}
        if len(days) < 3 or len(sources) < 3:
            continue
        result.append(
            {
                "family": family,
                "kind": "repeated_lookup",
                "query": s.open(family, rows[0]["query"]),
                "proposal": "Prepare a cited brief from the current matching sources.",
                "observed_days": len(days),
                "distinct_sources": len(sources),
                "observations": [
                    {"day": r["day"], "citation": r["ref"]} for r in rows[:60]
                ],
            }
        )
    result = result + patterns.suggestions(s)
    if reviewed:
        from .automations import assess

        result = [assess(s, c) for c in result]
        if not include_withheld:
            result = [c for c in result if c["review"]["shown"]]
    return sorted(result, key=lambda x: -x["observed_days"])


def preview(s, query, agent=False, destination="local", family=None, material=None):
    from .privacy import scrub

    query = scrub(query)
    if destination not in ("local", "webdav") or (agent and destination != "local"):
        raise ValueError("unsupported destination")
    if (family or material) and agent:
        raise ValueError("suggestion requires owner review")
    with s.tx():
        run = uid()
        body = f"# {query}\n\n"
        refs = []
        steps = []
        if material:
            body, refs, steps = material
            for ref in refs:
                s.evidence(ref)  # every cited excerpt must still be current
            items = []
        elif family:
            from .preparation import materialize

            body, refs, steps = materialize(s, family)
            items = []
        else:
            items = s.search(query, limit=5, agent=agent, learn=False)["items"]
            if not items:
                raise ValueError("no eligible sources")
        for item in items:
            ref = item["citation"]
            fresh = s.evidence(ref, agent)
            refs.append(ref)
            body += f"{fresh['text']}\n\nSource: {fresh['source']}, {fresh['locator']} [{ref}]\n\n"
        target = f"brief-{run}.md"
        plan = {
            "operation": "create_file",
            "filename": target,
            "content": body,
            "citations": refs,
            "preparation": steps,
            "target": str(s.directory.resolve() / "exports" / target),
        }
        if destination == "webdav":
            from .governance import require_network

            require_network("webdav")
            if not s.setting("dav"):
                raise ValueError("no WebDAV collection configured")
            from .delivery import credential_id

            plan.update(
                credential=credential_id(s),
                operation="publish_webdav",
                target=s.setting("dav") + target,
                destination_epoch=s.setting("dav_epoch"),
            )
        digest = hashlib.sha256(canonical(plan)).hexdigest()
        now = time.time()
        s.db.execute(
            "INSERT INTO run VALUES(?,?,?,?,?,?)",
            (run, "ready", now + 900, s.seal(run, plan), digest, now),
        )
        s.db.executemany(
            "INSERT INTO dependency VALUES(?,?)", ((run, ref) for ref in refs)
        )
        if family:
            from .automations import note

            note(s, family, "prepared", run)
        return {
            "id": run,
            "state": "ready",
            "digest": digest,
            "expires": now + 900,
            **plan,
        }


def runs(s):
    s.db.execute(
        "UPDATE run SET state='expired',plan=NULL WHERE state='ready' AND expires<?",
        (time.time(),),
    )
    return [
        dict(r)
        for r in s.db.execute(
            "SELECT id,state,expires,digest,created FROM run ORDER BY created DESC LIMIT 100"
        )
    ]


def inspect_run(s, rid):
    runs(s)
    row = s.db.execute("SELECT * FROM run WHERE id=?", (rid,)).fetchone()
    if not row:
        raise ValueError("unknown preview")
    return {
        "id": rid,
        "state": row["state"],
        "expires": row["expires"],
        "digest": row["digest"],
        "remote_receipt": bool(
            s.db.execute("SELECT 1 FROM delivery WHERE run=?", (rid,)).fetchone()
        ),
        "withdrawable": row["state"] == "applied"
        and bool(
            s.db.execute("SELECT 1 FROM local_receipt WHERE run=?", (rid,)).fetchone()
        ),
        **(s.open(rid, row["plan"]) if row["plan"] else {}),
    }


def cancel(s, rid):
    with s.tx():
        state = inspect_run(s, rid)["state"]
        if state == "ready":
            s.db.execute("UPDATE run SET state='canceled',plan=NULL WHERE id=?", (rid,))
        elif state != "canceled":
            raise ValueError(f"cannot cancel {state} run")
    return {"id": rid, "state": "canceled"}


def require_private_directory(path):
    filesystem.private_directory(path)


def approval_matches(s, rid):
    row = s.db.execute(
        "SELECT a.digest,r.plan,r.digest FROM approval a JOIN run r ON r.id=a.run WHERE r.id=?",
        (rid,),
    ).fetchone()
    if not row or row[1] is None:
        return False
    return (
        row[0] == row[2] == hashlib.sha256(canonical(s.open(rid, row[1]))).hexdigest()
    )


def approve(s, rid, digest):
    # Commit approval before I/O. If a process dies after publishing the hard
    # link, the retained staging inode lets the next process recognize its write.
    with s.tx():
        plan = inspect_run(s, rid)
        if plan["digest"] != digest:
            raise ValueError("preview changed")
        if plan["state"] == "applied":
            return {"id": rid, "state": "applied"}
        if plan["state"] not in ("ready", "approved"):
            raise ValueError("preview unavailable: " + plan["state"])
        s.db.execute(
            "INSERT OR REPLACE INTO approval VALUES(?,?,?)", (rid, digest, time.time())
        )
        s.db.execute("UPDATE run SET state='approved' WHERE id=?", (rid,))
    return finish(s, rid)


def finish(s, rid):
    p = inspect_run(s, rid)
    if p.get("operation") == "withdraw_file":
        from . import compensation

        return compensation.finish(s, rid)
    if p.get("operation") in ("publish_webdav", "delete_webdav"):
        from .delivery import execute

        return execute(s, rid)
    with s.tx():
        plan = inspect_run(s, rid)
        if plan["state"] == "applied":
            return {"id": rid, "state": "applied"}
        if plan["state"] != "approved":
            return {"id": rid, "state": plan["state"]}
        refs = [
            r[0] for r in s.db.execute("SELECT ref FROM dependency WHERE run=?", (rid,))
        ]
        out = s.directory / "exports"
        target = out / plan["filename"]
        stage = out / ("." + rid + ".pending")
        require_private_directory(out)
        linked = (
            not filesystem.redirect(target)
            and not filesystem.redirect(stage)
            and target.exists()
            and stage.exists()
            and target.samefile(stage)
        )
        if not linked and not approval_matches(s, rid):
            s.db.execute("UPDATE run SET state='ready' WHERE id=?", (rid,))
            return {"id": rid, "state": "ready"}
        if not linked:
            try:
                for ref in refs:
                    s.evidence(ref)
            except ValueError:
                refs = []
            if set(refs) != set(plan["citations"]) or time.time() > plan["expires"]:
                state = "stale"
            elif target.exists() or filesystem.redirect(target):
                state = "conflict"
            else:
                # Recreate any partial staging file left by an interrupted write.
                stage.unlink(missing_ok=True)
                with stage.open("xb") as f:
                    f.write(plan["content"].encode())
                    f.flush()
                    os.fsync(f.fileno())
                filesystem.publish_link(stage, target)
                state = "applied"
        else:
            state = "applied"
        if state == "applied":
            from .compensation import remember as remember_receipt

            remember_receipt(
                s, rid, target, hashlib.sha256(plan["content"].encode()).hexdigest()
            )
        s.db.execute("UPDATE run SET state=?,plan=NULL WHERE id=?", (state, rid))
    stage.unlink(missing_ok=True)
    return {
        "id": rid,
        "state": state,
        "target": str(target) if state == "applied" else None,
    }


def recover(s):
    result = [
        finish(s, r[0])
        for r in s.db.execute("SELECT id FROM run WHERE state='approved'").fetchall()
    ]
    for r in s.db.execute("SELECT id FROM run WHERE state='applied'"):
        (s.directory / "exports" / ("." + r[0] + ".pending")).unlink(missing_ok=True)
    from .delivery import reconcile

    result.extend(
        reconcile(s, r[0])
        for r in s.db.execute(
            "SELECT id FROM run WHERE state IN ('dispatching','uncertain')"
        ).fetchall()
    )
    return result


def edit_preview(s, rid, expected, content):
    from .privacy import scrub

    if (
        not isinstance(content, str)
        or not content.strip()
        or len(content.encode()) > 60000
    ):
        raise ValueError("draft must be between 1 and 60000 UTF-8 bytes")
    with s.tx():
        p = inspect_run(s, rid)
        if (
            p["state"] not in ("ready", "approved")
            or (p["state"] == "approved" and p.get("operation") != "publish_webdav")
            or p["digest"] != expected
            or p["operation"] in ("withdraw_file", "delete_webdav")
        ):
            raise ValueError("preview changed or no longer editable")
        row = s.db.execute("SELECT plan FROM run WHERE id=?", (rid,)).fetchone()
        plan = s.open(rid, row[0])
        plan.update(content=scrub(content), human_edited=True)
        digest = hashlib.sha256(canonical(plan)).hexdigest()
        s.db.execute("DELETE FROM approval WHERE run=?", (rid,))
        s.db.execute(
            "UPDATE run SET state='ready',plan=?,digest=? WHERE id=?",
            (s.seal(rid, plan), digest, rid),
        )
        return inspect_run(s, rid)


def notification(s):
    with s.tx():
        now = time.time()
        if (
            s.setting("notices") != "on"
            or float(s.setting("notice_last", "0")) > now - 7 * 86400
        ):
            return None
        for candidate in suggestions(s):
            key = "notice_" + candidate["family"]
            if s.setting(key) is None:
                s.setting_set(key, str(now))
                s.setting_set("notice_last", str(now))
                return candidate
        return None
