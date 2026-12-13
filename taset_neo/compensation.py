"""Owner-reviewed compensation for files created by Neo."""

import hashlib
import os
import time

from . import filesystem
from .common import canonical, uid
from .recovery import sync_dir
from .workflows import approval_matches, inspect_run, require_private_directory


def remember(s, rid, target, digest):
    inode = target.stat()
    receipt = {
        "file": target.name,
        "sha256": digest,
        "ino": inode.st_ino,
        "dev": inode.st_dev,
    }
    s.db.execute(
        "INSERT OR IGNORE INTO local_receipt VALUES(?,?)", (rid, s.seal(rid, receipt))
    )


def matches(path, receipt):
    if filesystem.redirect(path) or not path.is_file():
        return False
    meta = path.stat()
    if (meta.st_dev, meta.st_ino) != (
        receipt["dev"],
        receipt["ino"],
    ) or meta.st_size > 131072:
        return False
    return hashlib.sha256(path.read_bytes()).hexdigest() == receipt["sha256"]


def preview(s, original):
    with s.tx():
        row = s.db.execute(
            "SELECT r.state,l.receipt FROM run r JOIN local_receipt l ON r.id=l.run WHERE r.id=?",
            (original,),
        ).fetchone()
        if not row or row["state"] != "applied":
            raise ValueError("no applied local file available to withdraw")
        receipt = s.open(original, row["receipt"])
        source = s.directory / "exports" / receipt["file"]
        if not matches(source, receipt):
            raise ValueError("the published file was moved or edited")
        rid = uid()
        target = s.directory / "withdrawn" / rid / receipt["file"]
        plan = {
            "operation": "withdraw_file",
            "original": original,
            "source": str(source.resolve()),
            "target": str(target.resolve()),
            "filename": receipt["file"],
            "receipt": receipt,
            "content": "Move the published file into the workspace withdrawal folder. Its contents are preserved.",
        }
        expires = time.time() + 900
        digest = hashlib.sha256(canonical(plan)).hexdigest()
        s.db.execute(
            "INSERT INTO run VALUES(?,?,?,?,?,?)",
            (rid, "ready", expires, s.seal(rid, plan), digest, time.time()),
        )
        return {
            "id": rid,
            "state": "ready",
            "digest": digest,
            "expires": expires,
            **plan,
        }


def finish(s, rid):
    with s.tx():
        p = inspect_run(s, rid)
        if p["state"] != "approved":
            return {"id": rid, "state": p["state"]}
        if not approval_matches(s, rid):
            s.db.execute("UPDATE run SET state='ready' WHERE id=?", (rid,))
            return {"id": rid, "state": "ready"}
        source = s.directory / "exports" / p["filename"]
        vault = s.directory / "withdrawn"
        require_private_directory(vault)
        destdir = vault / rid
        require_private_directory(destdir)
        target = destdir / p["filename"]
        if matches(target, p["receipt"]) and not source.exists():
            state = "applied"
        elif (
            time.time() >= p["expires"]
            or not matches(source, p["receipt"])
            or target.exists()
            or filesystem.redirect(target)
        ):
            state = "stale"
        else:
            if os.name == "nt":
                from .winfs import move

                move(source, target)
            else:
                os.rename(source, target)
            sync_dir(source.parent)
            sync_dir(destdir)
            if matches(target, p["receipt"]):
                state = "applied"
            else:
                # A concurrent external edit is kept intact; put it back only if
                # the original name is still free. Never replace a later file.
                try:
                    os.link(target, source, follow_symlinks=False)
                    target.unlink()
                except FileExistsError:
                    pass
                state = "conflict"
        s.db.execute("UPDATE run SET state=?,plan=NULL WHERE id=?", (state, rid))
        if state == "applied":
            s.db.execute(
                "UPDATE run SET state='withdrawn' WHERE id=?", (p["original"],)
            )
        return {"id": rid, "state": state, "target": str(target)}
