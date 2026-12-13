"""Follow only session logs in owner-selected directories. State is workspace-local."""

import json
import os
import stat
import time
from contextlib import contextmanager
from . import filesystem
from pathlib import Path

from .inputs import MAX_BYTES, parse_session


def register(sub):
    p = sub.add_parser(
        "watch", help="follow session JSONL files in selected project folders"
    )
    a = p.add_subparsers(dest="action", required=True)
    a.add_parser("add").add_argument("folder")
    a.add_parser("remove").add_argument("id")
    a.add_parser("list")
    a.add_parser("sync")
    loop = a.add_parser("run")
    loop.add_argument("--interval", type=int, default=15)


def init(s):
    s.db.executescript("""
        CREATE TABLE IF NOT EXISTS watched(id TEXT PRIMARY KEY, location BLOB, dev INTEGER, ino INTEGER);
        CREATE TABLE IF NOT EXISTS watch_seen(
            watch TEXT REFERENCES watched ON DELETE CASCADE, ident TEXT, stamp TEXT,
            source TEXT, digest TEXT, PRIMARY KEY(watch, ident)
        );
    """)


@contextmanager
def folder_view(path):
    if os.name == "nt":
        from .winfs import pinned_folder

        with pinned_folder(path) as identity:
            yield identity, path
    else:
        fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
        try:
            st = os.fstat(fd)
            yield (st.st_dev, st.st_ino), fd
        finally:
            os.close(fd)


def open_entry(folder, fd, name):
    if os.name == "nt":
        from .winfs import watched_stream

        return watched_stream(folder / name)
    return os.fdopen(
        os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb"
    )


def add(s, folder):
    filesystem.reject_reparse_chain(Path(folder).expanduser())
    path = Path(folder).expanduser().resolve(strict=True)
    key = s.tag("watch", str(path).encode())
    with folder_view(path) as (identity, _), s.tx():
        s.db.execute(
            "INSERT INTO watched VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET dev=excluded.dev,ino=excluded.ino",
            (key, s.seal(key, str(path)), *identity),
        )
    return {
        "id": key,
        "folder": str(path),
        "scope": "immediate .jsonl files",
        "new_sources": "private",
    }


def sync_file(s, watch, folder, fd, name):
    identity = str(folder / name)
    ident = s.tag("identity", identity.encode())
    with open_entry(folder, fd, name) as stream:
        file_fd = stream.fileno()
        st = os.fstat(file_fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_BYTES:
            return "unsupported"
        stamp = f"{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}"
        previous = s.db.execute(
            "SELECT * FROM watch_seen WHERE watch=? AND ident=?", (watch, ident)
        ).fetchone()
        if previous and previous["stamp"] == stamp:
            return "unchanged"
        raw = stream.read(st.st_size)
        end = os.fstat(file_fd)
        if (end.st_size, end.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
            return "writing"
    # An active exporter may have written half a UTF-8 character or JSON record.
    lines = raw[: raw.rfind(b"\n") + 1].decode("utf-8-sig").splitlines()
    spans = parse_session(lines)
    if not spans:
        return "waiting"
    with s.tx():
        if (
            s.setting("capture", "on") != "on"
            or not s.db.execute("SELECT 1 FROM watched WHERE id=?", (watch,)).fetchone()
        ):
            return "paused"
        old = s.db.execute(
            "SELECT id,version,agent,digest FROM source WHERE ident=?", (ident,)
        ).fetchone()
        if s.db.execute("SELECT 1 FROM erased WHERE ident=?", (ident,)).fetchone():
            return "deleted"
        # Manual edits and share changes take precedence over automated replacement.
        if old and (
            not previous
            or old["id"] != previous["source"]
            or old["digest"] != previous["digest"]
        ):
            return "owner_changed"
        receipt = s.ingest(
            name,
            spans,
            identity,
            bool(old and old["agent"]),
            "session",
            expected=old["version"] if old else None,
        )
        digest = s.db.execute(
            "SELECT digest FROM source WHERE id=?", (receipt["source"],)
        ).fetchone()[0]
        s.db.execute(
            "INSERT OR REPLACE INTO watch_seen VALUES(?,?,?,?,?)",
            (watch, ident, stamp, receipt["source"], digest),
        )
        return "imported"


def sync(s):
    counts = {}
    if s.setting("capture", "on") != "on":
        return {"paused": True}
    for row in list(s.db.execute("SELECT * FROM watched ORDER BY id")):
        folder = Path(s.open(row["id"], row["location"]))
        try:
            with folder_view(folder) as (identity, fd):
                if (row["dev"], row["ino"]) != identity:
                    raise ValueError("selected directory replaced")
                for name in sorted(os.listdir(fd)):
                    if not name.endswith(".jsonl"):
                        continue
                    try:
                        state = sync_file(s, row["id"], folder, fd, name)
                    except (OSError, ValueError):
                        state = "unreadable"
                    counts[state] = counts.get(state, 0) + 1
        except (ValueError, OSError):
            counts["unavailable_folders"] = counts.get("unavailable_folders", 0) + 1
    return counts


def dispatch(s, a):
    init(s)
    if a.action == "add":
        return add(s, a.folder)
    if a.action == "remove":
        if not s.db.execute("DELETE FROM watched WHERE id=?", (a.id,)).rowcount:
            raise ValueError("unknown watch")
        return {"stopped": a.id}
    if a.action == "list":
        return [
            {"id": r["id"], "folder": s.open(r["id"], r["location"])}
            for r in s.db.execute("SELECT * FROM watched")
        ]
    if a.action == "sync":
        return sync(s)
    if not 2 <= a.interval <= 3600:
        raise ValueError("interval must be 2–3600 seconds")
    try:
        while True:
            print(json.dumps(sync(s)), flush=True)
            time.sleep(a.interval)
    except KeyboardInterrupt:
        return {"stopped": True}
