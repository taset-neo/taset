"""Authenticated team handoffs: Ed25519-signed wrappers around existing traces.

A workspace holds one signing key, sealed by the Store (never stored in the
clear). Its fingerprint is shown so teammates can pin it out of band. The owner
explicitly trusts a signer by name, public key and the fingerprint they checked
elsewhere; untrusting revokes it, so later imports fail. A signed file carries
only a fingerprint, never a key: authority comes solely from the locally pinned
key. Verification proves the file is unaltered and was signed by the holder of
that key. It does not prove who the person is, their employment, or SSO
membership, and the content stays private, untrusted, never agent-shared evidence.
"""

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import time
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from . import filesystem, traces
from .common import canonical
from .privacy import scrub

SCHEMA = "taset.signed_trace"
VERSION = 1
DOMAIN = "taset.signed_trace.v1"
TOP_KEYS = {"schema", "version", "trace", "signer", "signature"}
FINGERPRINT = re.compile(r"[0-9a-f]{64}")
CLAIM = (
    "Verified: the file is unaltered and was signed by the holder of the pinned key. "
    "This does not prove the person's identity, employment or SSO membership. "
    "The content remains private, untrusted evidence and is never shared with agents."
)


# --- keys ------------------------------------------------------------------


def fingerprint_of(public_raw):
    return hashlib.sha256(public_raw).hexdigest()


def display(fingerprint):
    """Human-checkable form: 16 groups of four."""
    return " ".join(fingerprint[i : i + 4] for i in range(0, 64, 4))


def normalize_fingerprint(value):
    if not isinstance(value, str):
        raise ValueError("invalid fingerprint")
    text = value.strip().lower()
    if text.startswith("sha256:"):
        text = text[7:]
    text = re.sub(r"[\s:-]", "", text)
    if not FINGERPRINT.fullmatch(text):
        raise ValueError("invalid fingerprint")
    return text


def _public_raw(value):
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, TypeError, ValueError):
        raise ValueError("invalid public key") from None
    if len(raw) != 32:
        raise ValueError("invalid public key")
    try:
        Ed25519PublicKey.from_public_bytes(raw)
    except ValueError:
        raise ValueError("invalid public key") from None
    return raw


def _init(store):
    # Individual statements: executescript would commit an open transaction.
    for statement in (
        "CREATE TABLE IF NOT EXISTS team_signer(slot TEXT PRIMARY KEY, body BLOB NOT NULL)",
        "CREATE TABLE IF NOT EXISTS team_trusted("
        "fingerprint TEXT PRIMARY KEY, body BLOB NOT NULL, revoked REAL)",
        "CREATE TABLE IF NOT EXISTS team_received("
        "trace_digest TEXT NOT NULL, fingerprint TEXT NOT NULL, body BLOB NOT NULL, "
        "PRIMARY KEY(trace_digest, fingerprint))",
    ):
        store.db.execute(statement)


def _signer(store):
    """Return (private key, raw public key), creating the sealed key on first use."""
    _init(store)
    with store.tx():
        row = store.db.execute(
            "SELECT body FROM team_signer WHERE slot='workspace'"
        ).fetchone()
        if row:
            secret = base64.b64decode(store.open("team-signer", row[0])["private"])
            key = Ed25519PrivateKey.from_private_bytes(secret)
        else:
            key = Ed25519PrivateKey.generate()
            secret = key.private_bytes(
                serialization.Encoding.Raw,
                serialization.PrivateFormat.Raw,
                serialization.NoEncryption(),
            )
            store.db.execute(
                "INSERT INTO team_signer VALUES('workspace',?)",
                (
                    store.seal(
                        "team-signer",
                        {"private": base64.b64encode(secret).decode(), "created": time.time()},
                    ),
                ),
            )
        public = key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        return key, public


def identity(store):
    _, public = _signer(store)
    fp = fingerprint_of(public)
    return {
        "fingerprint": fp,
        "fingerprint_display": display(fp),
        "public_key": base64.b64encode(public).decode(),
        "note": "Share the public key; give the fingerprint to teammates by another "
        "channel (call, chat, in person) so they can confirm it before trusting.",
    }


def _name(value):
    if not isinstance(value, str):
        raise ValueError("name a trusted signer")
    value = scrub(" ".join(value.split()))
    if not 1 <= len(value) <= 80 or any(ord(c) < 32 for c in value):
        raise ValueError("signer name must be 1–80 printable characters")
    return value


def trust(store, name, public_key, expected_fingerprint):
    """Pin a signer. The owner must supply the fingerprint they checked elsewhere."""
    _init(store)
    name = _name(name)
    raw = _public_raw(public_key)
    fp = fingerprint_of(raw)
    if not hmac.compare_digest(fp, normalize_fingerprint(expected_fingerprint)):
        raise ValueError("public key does not match the expected fingerprint")
    with store.tx():
        body = {
            "name": name,
            "public_key": base64.b64encode(raw).decode(),
            "trusted_at": time.time(),
        }
        store.db.execute(
            "INSERT OR REPLACE INTO team_trusted VALUES(?,?,NULL)",
            (fp, store.seal("team-trusted:" + fp, body)),
        )
    return {"trusted": name, "fingerprint": fp, "fingerprint_display": display(fp)}


def untrust(store, fingerprint):
    _init(store)
    fp = normalize_fingerprint(fingerprint)
    with store.tx():
        cur = store.db.execute(
            "UPDATE team_trusted SET revoked=? WHERE fingerprint=? AND revoked IS NULL",
            (time.time(), fp),
        )
        if cur.rowcount != 1:
            raise ValueError("no active trusted signer with that fingerprint")
    return {"revoked": fp}


def signers(store):
    _init(store)
    out = []
    for row in store.db.execute("SELECT * FROM team_trusted ORDER BY fingerprint"):
        body = store.open("team-trusted:" + row["fingerprint"], row["body"])
        out.append(
            {
                "name": body["name"],
                "fingerprint": row["fingerprint"],
                "active": row["revoked"] is None,
            }
        )
    return out


def _pinned(store, fp):
    """The active pinned key for a fingerprint, or an error. Never from the file."""
    row = store.db.execute(
        "SELECT body,revoked FROM team_trusted WHERE fingerprint=?", (fp,)
    ).fetchone()
    if not row:
        raise ValueError("signer is not trusted; verify the fingerprint and trust it first")
    if row["revoked"] is not None:
        raise ValueError("trust in this signer was revoked")
    body = store.open("team-trusted:" + fp, row["body"])
    raw = _public_raw(body["public_key"])
    if fingerprint_of(raw) != fp:
        raise ValueError("pinned key is corrupt")
    return body["name"], raw


# --- signing ---------------------------------------------------------------


def _signed_bytes(fp, body, digest):
    return canonical(
        {"domain": DOMAIN, "fingerprint": fp, "trace_digest": digest, "trace": body}
    )


def preview(store, citations, purpose):
    packet = traces.preview(store, citations, purpose)
    return {**packet, "signer": identity(store)["fingerprint_display"]}


def export(store, citations, purpose, digest, output):
    """Sign and publish only what the owner previewed (exact digest), never replacing."""
    with store.tx():  # availability, expiry and digest are checked under one lock
        body = traces.build(store, citations, purpose)
        actual = traces.digest_of(body)
        if not isinstance(digest, str) or not hmac.compare_digest(actual, digest):
            raise ValueError("digest does not match the current preview; preview again")
        target = Path(output).expanduser()
        filesystem.reject_reparse_chain(target.parent)
        if not target.parent.is_dir():
            raise ValueError("output folder does not exist")
        key, public = _signer(store)
        fp = fingerprint_of(public)
        signature = key.sign(_signed_bytes(fp, body, actual))
        document = {
            "schema": SCHEMA,
            "version": VERSION,
            "trace": {**body, "integrity": {"algorithm": "sha256", "digest": actual}},
            "signer": {"fingerprint": fp},
            "signature": {
                "algorithm": "ed25519",
                "value": base64.b64encode(signature).decode(),
            },
        }
        data = json.dumps(document, ensure_ascii=False, indent=2).encode() + b"\n"
        with filesystem.staged_path(target.parent) as stage:
            with open(stage, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            filesystem.publish(stage, target)  # no-replace: fails if target exists
    return {
        "path": str(target),
        "digest": actual,
        "observations": len(body["observations"]),
        "signer_fingerprint": fp,
        "signer_fingerprint_display": display(fp),
    }


def verify(store, document):
    """Check envelope, pinned key and signature. Returns (body, digest, issuer, fp)."""
    if not isinstance(document, dict) or set(document) != TOP_KEYS:
        raise ValueError("not a signed Tacet trace (unsigned traces use `trace import`)")
    if document["schema"] != SCHEMA or document["version"] != VERSION:
        raise ValueError("unsupported signed trace schema or version")
    signer, sig = document["signer"], document["signature"]
    if not isinstance(signer, dict) or set(signer) != {"fingerprint"}:
        raise ValueError("invalid signer block; embedded keys are never accepted")
    if (
        not isinstance(sig, dict)
        or set(sig) != {"algorithm", "value"}
        or sig["algorithm"] != "ed25519"
        or not isinstance(sig["value"], str)
    ):
        raise ValueError("invalid signature block")
    fp = signer["fingerprint"]
    if not isinstance(fp, str) or not FINGERPRINT.fullmatch(fp):
        raise ValueError("invalid signer fingerprint")
    _init(store)
    issuer, raw = _pinned(store, fp)
    try:
        signature = base64.b64decode(sig["value"], validate=True)
        body, digest = traces.validate(document["trace"])
        Ed25519PublicKey.from_public_bytes(raw).verify(
            signature, _signed_bytes(fp, body, digest)
        )
    except (InvalidSignature, binascii.Error):
        raise ValueError("signature verification failed; the file was altered or forged") from None
    return body, digest, issuer, fp


def import_signed(store, path, reimport_deleted=False):
    """Verify against the pinned key, then ingest as ordinary private observations."""
    document = traces._read(path)
    with store.tx():  # trust status is re-read in the same transaction as the write
        body, digest, issuer, fp = verify(store, document)
        provenance = {
            "verified": True,
            "algorithm": "ed25519",
            "issuer": issuer,
            "fingerprint": fp,
        }
        spans = []
        for item in body["observations"]:
            span = {
                "text": item["text"],
                "locator": item.get("locator") or f"trace observation {item['id']}",
                "trust": "untrusted_import",
                "provenance": {
                    "origin": "imported_trace",
                    "trace_digest": digest,
                    "observation": item["id"],
                    "purpose": body["purpose"],
                    "signature": provenance,
                },
            }
            for field in ("recorded_at", "task", "claim"):
                if item.get(field):
                    span[field] = item[field]
            spans.append(span)
        result = traces.store_trace(store, digest, spans, reimport_deleted)
        store.db.execute(
            "INSERT OR REPLACE INTO team_received VALUES(?,?,?)",
            (
                digest,
                fp,
                store.seal(
                    "team-received:" + digest + fp,
                    {"issuer": issuer, "verified_at": time.time()},
                ),
            ),
        )
    return {
        **result,
        "trace_digest": digest,
        "private": not result.get("shared", False),
        "verified": True,
        "issuer": issuer,
        "signer_fingerprint": fp,
        "statement": CLAIM,
    }


def received(store):
    _init(store)
    out = []
    for row in store.db.execute("SELECT * FROM team_received ORDER BY trace_digest"):
        body = store.open(
            "team-received:" + row["trace_digest"] + row["fingerprint"], row["body"]
        )
        out.append(
            {
                "trace_digest": row["trace_digest"],
                "fingerprint": row["fingerprint"],
                "issuer": body["issuer"],
            }
        )
    return out


# --- CLI -------------------------------------------------------------------


def register(subparsers):
    p = subparsers.add_parser(
        "team-trace", help="hand off traces signed by a workspace key pinned by teammates"
    )
    ops = p.add_subparsers(dest="team_action", required=True)
    ops.add_parser("identity", help="show this workspace's signer fingerprint and public key")
    ops.add_parser("signers", help="list pinned signers")
    t = ops.add_parser("trust", help="pin a teammate's signer key")
    t.add_argument("--name", required=True)
    t.add_argument("--public-key", required=True)
    t.add_argument("--fingerprint", required=True, help="fingerprint confirmed out of band")
    ops.add_parser("untrust").add_argument("fingerprint")
    for name in ("preview", "export"):
        cmd = ops.add_parser(name)
        cmd.add_argument("citations", nargs="+")
        cmd.add_argument("--purpose", required=True)
        if name == "export":
            cmd.add_argument("--digest", required=True)
            cmd.add_argument("--output", required=True)
    imp = ops.add_parser("import")
    imp.add_argument("path")
    imp.add_argument("--reimport-deleted", action="store_true")


def dispatch(store, args):
    action = args.team_action
    if action == "identity":
        return identity(store)
    if action == "signers":
        return {"signers": signers(store), "received": received(store)}
    if action == "trust":
        return trust(store, args.name, args.public_key, args.fingerprint)
    if action == "untrust":
        return untrust(store, args.fingerprint)
    if action == "preview":
        return preview(store, args.citations, args.purpose)
    if action == "export":
        return export(store, args.citations, args.purpose, args.digest, args.output)
    if action == "import":
        if store.setting("capture", "on") != "on":
            raise ValueError("imports paused")
        return import_signed(store, args.path, args.reimport_deleted)
    raise ValueError("unknown team-trace action")
