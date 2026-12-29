"""One encrypted content store per local workspace. CLI processes share SQLite transactions."""

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import workflows, patterns, chronology, recovery, audit
from . import filesystem, folding, keys, governance, ranking
from .privacy import scrub, scrub_spans
from .common import canonical, uid, words


class Store:
    def __init__(self, home, workspace):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", workspace):
            raise ValueError("invalid workspace")
        if os.name == "nt" and Path(workspace).is_reserved():
            raise ValueError("reserved Windows workspace name")
        self.directory = Path(home).expanduser() / workspace
        filesystem.private_directory(self.directory)
        for name in (
            "memory.db",
            "memory.db-shm",
            "memory.db-wal",
            "memory.db-journal",
            "workspace.key",
        ):
            file = self.directory / name
            if os.name == "nt" and file.exists() and not filesystem.is_private(file):
                raise ValueError("workspace file has a non-private ACL")
            if filesystem.redirect(file):
                raise ValueError("workspace file is redirected")
        self.key, self.key_storage = keys.load(self.directory)
        self.cipher = AESGCM(self.key)
        self.db = sqlite3.connect(
            self.directory / "memory.db", timeout=10, isolation_level=None
        )
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        if self.db.execute("PRAGMA user_version").fetchone()[0] > folding.VERSION:
            raise ValueError("newer workspace format")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS source(
          id TEXT PRIMARY KEY, ident TEXT UNIQUE, version INTEGER NOT NULL,
          digest TEXT NOT NULL, agent INTEGER NOT NULL, metadata BLOB NOT NULL, changed REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS span(
          id TEXT PRIMARY KEY, source TEXT REFERENCES source ON DELETE CASCADE,
          pos INTEGER NOT NULL, body BLOB NOT NULL);
        CREATE INDEX IF NOT EXISTS span_source ON span(source);
        CREATE TABLE IF NOT EXISTS applicability(
          span TEXT PRIMARY KEY REFERENCES span ON DELETE CASCADE, task TEXT, expires REAL);
        CREATE TABLE IF NOT EXISTS settings(name TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS erased(ident TEXT PRIMARY KEY, erased_at REAL NOT NULL);
        """)
        if not self.db.execute("PRAGMA user_version").fetchone()[0]:
            with self.tx():
                if not self.db.execute("PRAGMA user_version").fetchone()[0]:  # not set up by another process meanwhile
                    folding.create(self.db)
                    from .privacy import RULES_VERSION
                    self.setting_set("privacy_rules", str(RULES_VERSION))  # nothing here predates today's rules
        workflows.initialize(self)
        patterns.initialize(self)
        chronology.initialize(self)
        audit.initialize(self)

    @contextmanager
    def tx(self, *, read_only=False):
        if self.db.in_transaction:
            savepoint = "sp_" + uid()
            self.db.execute(f"SAVEPOINT {savepoint}")
            try:
                yield
            except BaseException:
                self.db.execute(f"ROLLBACK TO {savepoint}")
                raise
            finally:
                self.db.execute(f"RELEASE {savepoint}")
            return
        self.db.execute("BEGIN" if read_only else "BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def tag(self, domain, data):
        return hmac.new(
            self.key, domain.encode() + b"\0" + data, hashlib.sha256
        ).hexdigest()

    def seal(self, identity, obj, small=False):
        nonce = secrets.token_bytes(12)
        data = folding.pack(canonical(obj)) if small else canonical(obj)
        return nonce + self.cipher.encrypt(nonce, data, identity.encode())

    def open(self, identity, blob):
        return json.loads(folding.unpack(self.cipher.decrypt(blob[:12], blob[12:], identity.encode())))

    def _save_span(self, ref, sid, pos, item):
        if folding.active(self.db):
            self.db.execute("INSERT INTO span(id,source,pos,body,passage) VALUES(?,?,?,?,?)",
                            (ref, sid, pos, self.seal(ref, item, small=True), folding.passage(self, item["text"])))
            return
        self.db.execute("INSERT INTO span(id,source,pos,body) VALUES(?,?,?,?)", (ref, sid, pos, self.seal(ref, item)))
        self.db.executemany("INSERT INTO term VALUES(?,?)",
                            ((self.tag("term", w.encode()), ref) for w in words(item["text"])))

    def _reword_span(self, ref, item):
        """Replace an excerpt's content and its search words. The caller holds the transaction."""
        text = item.get("text", "")
        if folding.active(self.db):
            self.db.execute("UPDATE span SET body=?, passage=? WHERE id=?",
                            (self.seal(ref, item, small=True), folding.passage(self, text), ref))
            return
        self.db.execute("UPDATE span SET body=? WHERE id=?", (self.seal(ref, item), ref))
        self.db.execute("DELETE FROM term WHERE span=?", (ref,))
        self.db.executemany("INSERT OR IGNORE INTO term VALUES(?,?)",
                            ((self.tag("term", w.encode()), ref) for w in words(text)))

    def setting(self, name, default=None):
        if name == "learning" and not governance.learning_allowed():
            return "off"
        row = self.db.execute(
            "SELECT value FROM settings WHERE name=?", (name,)
        ).fetchone()
        return row[0] if row else default

    def setting_set(self, name, value):
        self.db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (name, value))

    def ingest(
        self,
        name,
        spans,
        identity,
        agent=False,
        kind="text",
        expected=None,
        restore=False,
        recovered=None,
    ):
        name = scrub(name)
        spans = scrub_spans(spans)
        if not spans or not any(s["text"].strip() for s in spans):
            raise ValueError("no readable evidence")
        ident = self.tag("identity", identity.encode())
        digest = self.tag("revision", canonical([name, kind, spans]))
        with self.tx():
            if self.setting("capture", "on") != "on" and expected is None:
                raise ValueError("workspace ingestion paused")
            if kind == "window" and self.setting("capture", "on") != "on":
                raise ValueError("window capture paused")
            if self.db.execute(
                "SELECT 1 FROM erased WHERE ident=?", (ident,)
            ).fetchone():
                if not restore:
                    raise ValueError("previously deleted; explicit reimport required")
                self.db.execute("DELETE FROM erased WHERE ident=?", (ident,))
            old = self.db.execute(
                "SELECT * FROM source WHERE ident=?", (ident,)
            ).fetchone()
            if expected is not None and (not old or expected != old["version"]):
                raise ValueError("source revision changed")
            sid = old["id"] if old else (recovered[0] if recovered else uid())
            if old and old["digest"] == digest and bool(old["agent"]) == agent:
                return {"source": sid, "revision": old["version"], "unchanged": True}
            version = old["version"] + 1 if old else (recovered[1] if recovered else 1)
            if old:
                recovery.retire(self, sid)
            self.db.execute("DELETE FROM span WHERE source=?", (sid,))
            meta = self.seal(sid, {"name": name, "kind": kind, "identity": identity})
            self.db.execute(
                """INSERT INTO source VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                version=excluded.version,digest=excluded.digest,agent=excluded.agent,
                metadata=excluded.metadata,changed=excluded.changed""",
                (sid, ident, version, digest, int(agent), meta, time.time()),
            )
            for pos, item in enumerate(spans):
                ref = f"{sid}.{version}.{pos + 1}"
                self._save_span(ref, sid, pos, item)
                chronology.index(self, ref, item)
                if item.get("task") or item.get("expires"):
                    self.db.execute(
                        "INSERT INTO applicability VALUES(?,?,?)",
                        (
                            ref,
                            self.tag("task", item["task"].casefold().encode())
                            if item.get("task")
                            else None,
                            item.get("expires"),
                        ),
                    )
            if kind == "session" and self.setting("learning") == "on":
                patterns.index_session(self, sid, version, spans)
            elif kind == "window" and self.setting("learning") == "on":
                patterns.index_window(self, sid, version, spans)
            return {"source": sid, "revision": version, "spans": len(spans)}

    def evidence(self, ref, agent=False, task=""):
        row = self.db.execute(
            """SELECT p.body,s.* FROM span p JOIN source s ON s.id=p.source
            LEFT JOIN applicability a ON a.span=p.id
            WHERE p.id=? AND (?=0 OR s.agent=1) AND (a.task IS NULL OR a.task=?)
            AND (a.expires IS NULL OR a.expires>?)""",
            (ref, int(agent), self.tag("task", task.casefold().encode()), time.time()),
        ).fetchone()
        if not row:
            raise ValueError("citation unavailable")
        cutoff = governance.retention_cutoff(time.time())
        if cutoff is not None and row["changed"] < cutoff:
            raise ValueError("citation unavailable")  # past the organization's retention period
        meta = self.open(row["id"], row["metadata"])
        entry = {
            "citation": ref,
            "source": meta["name"],
            "kind": meta["kind"],
            "revision": row["version"],
            "indexed_at": row["changed"],
            **self.open(ref, row["body"]),
        }
        if agent and not governance.agent_may_read(entry):
            raise ValueError("citation unavailable")
        return entry

    def search(
        self,
        query,
        limit=5,
        agent=False,
        learn=True,
        task="",
        since=None,
        until=None,
        channel=None,
    ):
        query = scrub(query)
        if len(query) > 2000:
            raise ValueError("query exceeds 2000 characters")
        all_tokens = words(query)
        stop = {
            "a",
            "an",
            "the",
            "is",
            "of",
            "to",
            "in",
            "on",
            "and",
            "for",
            "what",
            "when",
            "my",
            "me",
            "please",
            "find",
        }
        tokens = sorted(all_tokens - stop or all_tokens)[:64]
        if not tokens or not 1 <= limit <= 20:
            raise ValueError("provide a query and a limit of 1–20")
        start, end = chronology.instant(since), chronology.instant(until)
        if start is not None and end is not None and start >= end:
            raise ValueError("since must precede until")
        bounds = ""
        bound_values = []
        if start is not None:
            bounds += " AND e.at >= ?"
            bound_values.append(start)
        if end is not None:
            bounds += " AND e.at < ?"
            bound_values.append(end)
        join = "JOIN event_time e ON e.span=p.id" if bounds else ""
        with self.tx(read_only=not learn):
            allowed = (int(agent), self.tag("task", task.casefold().encode()), time.time(), *bound_values)
            access = f"""(?=0 OR s.agent=1) AND (a.task IS NULL OR a.task=?)
              AND (a.expires IS NULL OR a.expires>?) {bounds}"""
            if folding.active(self.db):
                rows = ranking.best(self, tokens, access, allowed, join)
            else:  # a workspace that has not been compacted yet: count matching words
                rows = self.db.execute(
                    f"""SELECT p.id,p.source,count(*) AS hits,s.changed
                  FROM term t JOIN span p ON p.id=t.span JOIN source s ON s.id=p.source
                  LEFT JOIN applicability a ON a.span=p.id {join}
                  WHERE t.word IN ({",".join("?" for _ in tokens)}) AND {access}
                  GROUP BY p.id ORDER BY hits DESC,s.changed DESC,s.rowid DESC,p.pos LIMIT 300""",
                    (*(self.tag("term", w.encode()) for w in tokens), *allowed))
            items = []
            seen = set()
            readings = set()  # one hit per screen reading: its other paragraphs are the same moment
            for row in rows:
                try:
                    entry = self.evidence(row["id"], agent, task)
                except ValueError:  # outside policy: channel or retention
                    continue
                if channel and (entry.get("channel") or entry.get("kind")) != channel:
                    continue
                fingerprint = entry["text"].strip().casefold()
                if fingerprint in seen or (entry.get("kind") == "window" and row["source"] in readings):
                    continue
                seen.add(fingerprint)
                if entry.get("kind") == "window":
                    readings.add(row["source"])
                entry["matched_terms"] = row["hits"]
                items.append(entry)
                if len(items) == limit:
                    break
            if learn and not task and not bounds and not channel:
                workflows.remember(self, query, items)
        claims = {}
        for item in items:
            if item.get("claim"):
                key = (item["claim"].casefold(), item.get("task", "").casefold())
                claims.setdefault(key, set()).add(item["text"].casefold())
        disputed = any(len(vals) > 1 for vals in claims.values())
        return {
            "status": "disputed"
            if disputed
            else ("matches" if items else "insufficient"),
            "items": items,
        }

    def sources(self):
        return [
            {
                "id": r["id"],
                "revision": r["version"],
                "agent": bool(r["agent"]),
                "name": self.open(r["id"], r["metadata"])["name"],
            }
            for r in self.db.execute("SELECT * FROM source ORDER BY changed DESC")
        ]

    def delete(self, sid):
        with self.tx():
            row = self.db.execute(
                "SELECT ident FROM source WHERE id=?", (sid,)
            ).fetchone()
            if not row:
                raise ValueError("source unavailable")
            self.db.execute(
                "INSERT OR REPLACE INTO erased VALUES(?,?)", (row[0], time.time())
            )
            recovery.retire(self, sid)
            self.db.execute("DELETE FROM source WHERE id=?", (sid,))
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return {"deleted": sid}

    def compact(self):
        """Index repeated text once and compress excerpts (see folding.py), then give freed space back to the
        disk. No excerpt, citation or time is lost. Safe to run again; other Taset processes wait meanwhile."""
        files = [self.directory / n for n in ("memory.db", "memory.db-wal")]
        size = lambda: sum(f.stat().st_size for f in files if f.exists())  # noqa: E731
        before = size()
        folded = folding.convert(self)
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        pages, unused, page = (self.db.execute(f"PRAGMA {n}").fetchone()[0]
                               for n in ("page_count", "freelist_count", "page_size"))
        folding.need_room(self, 2 * (pages - unused) * page + 10_000_000)  # VACUUM writes a copy, then the file
        self.db.execute("VACUUM")
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return {"folded": folded, "bytes_before": before, "bytes_after": size()}

    def rescrub_needed(self):
        from .privacy import RULES_VERSION
        return int(self.setting("privacy_rules", "1") or 1) < RULES_VERSION

    def rescrub(self, progress=None, batch=1000):
        """Apply today's credential rules to everything saved under older ones: excerpts (and their search
        words and similarity vectors), source details and chat logs. Works in small transactions so recording
        carries on; safe to stop and run again. Drafts are left alone: their approval fingerprint covers them
        and they expire within minutes."""
        from .privacy import RULES_VERSION
        counts = {"excerpts_checked": 0, "excerpts_cleaned": 0, "sources_cleaned": 0, "chats_cleaned": 0}

        def batches(sql, key):
            last = ""
            while True:
                rows = self.db.execute(sql, (last, batch)).fetchall()
                if not rows:
                    return
                yield rows
                last = rows[-1][key]

        for rows in batches("SELECT id, body FROM span WHERE id>? ORDER BY id LIMIT ?", "id"):
            changed = []
            for row in rows:
                item = self.open(row["id"], row["body"])
                clean = scrub(item)
                if clean != item:
                    changed.append((row["id"], clean))
            counts["excerpts_checked"] += len(rows)
            if changed:
                with self.tx():
                    for ref, clean in changed:
                        self._reword_span(ref, clean)
                        if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='embedding'").fetchone():
                            self.db.execute("DELETE FROM embedding WHERE ref=?", (ref,))  # recomputed on next run
                counts["excerpts_cleaned"] += len(changed)
            if progress:
                progress(counts)
        for rows in batches("SELECT id, metadata FROM source WHERE id>? ORDER BY id LIMIT ?", "id"):
            with self.tx():
                for row in rows:
                    meta = self.open(row["id"], row["metadata"])
                    clean = scrub(meta)
                    if clean != meta:
                        self.db.execute("UPDATE source SET metadata=? WHERE id=?", (self.seal(row["id"], clean), row["id"]))
                        counts["sources_cleaned"] += 1
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='chats'").fetchone():
            for rows in batches("SELECT id, body FROM chats WHERE id>? ORDER BY id LIMIT ?", "id"):
                with self.tx():
                    for row in rows:
                        body = self.open(f"chat-{row['id']}", row["body"])
                        clean = scrub(body)
                        if clean != body:
                            self.db.execute("UPDATE chats SET body=? WHERE id=?",
                                            (self.seal(f"chat-{row['id']}", clean), row["id"]))
                            counts["chats_cleaned"] += 1
        with self.tx():
            self.setting_set("privacy_rules", str(RULES_VERSION))
        return counts

    def revise(self, sid, expected, *, agent=None, ref=None, text=None):
        row = self.db.execute("SELECT * FROM source WHERE id=?", (sid,)).fetchone()
        if not row or row["version"] != expected:
            raise ValueError("source revision changed")
        meta = self.open(sid, row["metadata"])
        spans = []
        found = False
        for span in self.db.execute(
            "SELECT * FROM span WHERE source=? ORDER BY pos", (sid,)
        ):
            val = self.open(span["id"], span["body"])
            if span["id"] == ref:
                if not text or len(text) > 1200:
                    raise ValueError("correction must be 1–1200 characters")
                val = {**val, "text": text, "corrected": True}
                found = True
            spans.append(val)
        if ref and not found:
            raise ValueError("citation unavailable")
        return self.ingest(
            meta["name"],
            spans,
            meta["identity"],
            bool(row["agent"]) if agent is None else agent,
            meta["kind"],
            expected=expected,
        )
