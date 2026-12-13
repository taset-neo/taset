"""Conditional creation on an explicitly configured WebDAV collection."""

import hashlib
import http.client
import os
import time
from urllib.parse import urlsplit

from .common import canonical, uid
from .workflows import approval_matches, inspect_run


def credential_id(s):
    return s.tag("webdav-account", os.environ.get("TASET_WEBDAV_TOKEN", "").encode())


def collection(url):
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or any(c in url for c in "\r\n")
        or not parsed.path.endswith("/")
    ):
        raise ValueError(
            "choose an HTTPS collection URL ending in / without credentials or query"
        )
    return url


def request(method, url, body=None, headers=None):
    dest = urlsplit(url)
    conn = http.client.HTTPSConnection(dest.hostname, dest.port, timeout=10)
    try:
        fields = dict(headers or {})
        bearer = os.getenv("TASET_WEBDAV_TOKEN")
        if bearer:
            fields["Authorization"] = "Bearer " + bearer
        conn.request(method, dest.path, body=body, headers=fields)
        res = conn.getresponse()
        return res.status, res.read(65537), res.getheader("ETag")
    finally:
        conn.close()


def set_collection(s, url):
    if url != "off":
        from .governance import require_network

        require_network("webdav")
    value = collection(url) if url != "off" else ""
    with s.tx():
        if s.setting("dav", "") != value:
            s.setting_set("dav", value)
            epoch = int(s.setting("dav_epoch", "0")) + 1
            s.setting_set("dav_epoch", str(epoch))
    return {"destination": value or "disabled"}


def mark(s, rid, state):
    # Keep only a destination-bound receipt after dispatch. Reconciliation
    # requires no original evidence and cannot replay the write.
    s.db.execute("UPDATE run SET state=?,plan=NULL WHERE id=?", (state, rid))
    return {"id": rid, "state": state}


def execute(s, rid):
    # Claim exactly once in a durable transaction. Crashes after this transition
    # are reconciled by readback, never by issuing another PUT.
    with s.tx():
        p = inspect_run(s, rid)
        if p.get("operation") == "publish_webdav":
            from .governance import require_network

            require_network("webdav")  # a policy change also stops drafts approved earlier
        if p["state"] != "approved":
            return {"id": rid, "state": p["state"]}
        if not valid(s, p):
            return mark(s, rid, "stale")
        receipt = {
            "url": p["target"],
            "sha256": hashlib.sha256(p["content"].encode()).hexdigest(),
            "epoch": p["destination_epoch"],
            "credential": credential_id(s),
            "original": p.get("original"),
        }
        s.db.execute("INSERT INTO delivery VALUES(?,?)", (rid, s.seal(rid, receipt)))
        s.db.execute("UPDATE run SET state='dispatching' WHERE id=?", (rid,))
    with s.tx():
        # Another process may reconcile a claim after an abrupt shutdown.
        p = inspect_run(s, rid)
        if p["state"] != "dispatching":
            return {"id": rid, "state": p["state"]}
        if not valid(s, p):
            return mark(s, rid, "stale")
        try:
            if p["operation"] == "delete_webdav":
                code, _, _ = request(
                    "DELETE", p["target"], headers={"If-Match": p["etag"]}
                )
            else:
                code, _, _ = request(
                    "PUT",
                    p["target"],
                    p["content"].encode(),
                    {
                        "If-None-Match": "*",
                        "Content-Type": "text/markdown; charset=utf-8",
                    },
                )
        except (OSError, http.client.HTTPException):
            return mark(s, rid, "uncertain")
        if p["operation"] == "delete_webdav" and code in (200, 204):
            s.db.execute(
                "UPDATE run SET state='withdrawn' WHERE id=?", (p["original"],)
            )
            return mark(s, rid, "applied")
        if p["operation"] == "publish_webdav" and code == 201:
            return mark(s, rid, "applied")
        return mark(s, rid, "conflict" if code == 412 else "uncertain")


def valid(s, p):
    import time

    if (
        not approval_matches(s, p["id"])
        or not p.get("target")
        or p.get("credential") != credential_id(s)
        or p["expires"] <= time.time()
        or s.setting("dav_epoch") != p["destination_epoch"]
    ):
        return False
    if p["target"] != s.setting("dav", "") + p["filename"]:
        return False
    try:
        for ref in p["citations"]:
            s.evidence(ref)
    except ValueError:
        return False
    return True


def reconcile(s, rid):
    with s.tx():
        row = s.db.execute(
            "SELECT r.state,d.receipt FROM run r JOIN delivery d ON d.run=r.id WHERE r.id=?",
            (rid,),
        ).fetchone()
        if not row or row["state"] not in ("uncertain", "dispatching"):
            return {"id": rid, "state": row["state"] if row else "unavailable"}
        receipt = s.open(rid, row["receipt"])
        if s.setting("dav_epoch") != receipt["epoch"] or receipt.get(
            "credential"
        ) != credential_id(s):
            return mark(s, rid, "uncertain")
        try:
            status, content, _ = request("GET", receipt["url"])
        except (OSError, http.client.HTTPException):
            return mark(s, rid, "uncertain")
        if receipt.get("original"):
            if status == 404:
                s.db.execute(
                    "UPDATE run SET state='withdrawn' WHERE id=?",
                    (receipt["original"],),
                )
                return mark(s, rid, "applied")
            return mark(s, rid, "uncertain")
        matched = (
            status == 200 and hashlib.sha256(content).hexdigest() == receipt["sha256"]
        )
        return mark(s, rid, "applied" if matched else "uncertain")


def preview_withdrawal(s, rid):
    with s.tx():
        row = s.db.execute(
            "SELECT r.state,d.receipt FROM run r JOIN delivery d ON r.id=d.run WHERE r.id=?",
            (rid,),
        ).fetchone()
        if not row or row["state"] != "applied":
            raise ValueError("no applied publication")
        receipt = s.open(rid, row["receipt"])
        if (
            receipt.get("original")
            or receipt.get("credential") != credential_id(s)
            or receipt["epoch"] != s.setting("dav_epoch")
        ):
            raise ValueError("original account or destination unavailable")
        status, body, etag = request("GET", receipt["url"])
        if (
            status != 200
            or hashlib.sha256(body).hexdigest() != receipt["sha256"]
            or not etag
            or not etag.startswith('"')
            or not etag.endswith('"')
        ):
            raise ValueError(
                "cannot withdraw: content changed or provider lacks a strong ETag"
            )
        undo = uid()
        p = {
            "operation": "delete_webdav",
            "target": receipt["url"],
            "filename": receipt["url"].rsplit("/", 1)[1],
            "destination_epoch": receipt["epoch"],
            "credential": credential_id(s),
            "etag": etag,
            "original": rid,
            "citations": [],
            "content": "Delete this exact remote document revision.",
        }
        digest = hashlib.sha256(canonical(p)).hexdigest()
        now = time.time()
        s.db.execute(
            "INSERT INTO run VALUES(?,?,?,?,?,?)",
            (undo, "ready", now + 900, s.seal(undo, p), digest, now),
        )
        return inspect_run(s, undo)
