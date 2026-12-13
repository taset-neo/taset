"""Encrypted source archives. A separately held live key directory governs recovery."""

import hashlib
import hmac
import json
import os
import re
import secrets
import zipfile
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .common import canonical
from . import filesystem


def sync_dir(path):
    filesystem.sync_directory(path)


def create_secret(path):
    try:
        with os.fdopen(
            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
        ) as f:
            f.write(secrets.token_bytes(32))
            f.flush()
            os.fsync(f.fileno())
        sync_dir(path.parent)
    except FileExistsError:
        pass
    if not filesystem.is_private(path) or path.stat().st_size != 32:
        raise ValueError("invalid recovery key")
    return path.read_bytes()


def guard_dir(s, path, create=False):
    filesystem.reject_reparse_chain(Path(path).expanduser())
    path = Path(path).expanduser().resolve()
    configured = s.setting("recovery_guard")
    if configured and configured != str(path):
        raise ValueError("workspace already has a live recovery key directory")
    if path.is_relative_to(s.directory.resolve()):
        raise ValueError("keep the recovery keys outside the workspace")
    if create:
        filesystem.private_directory(path)
    if not path.is_dir() or not filesystem.is_private(path):
        raise ValueError("recovery keys require a private directory (0700)")
    binding = hashlib.sha256(str(s.directory.resolve()).encode()).hexdigest()
    owner = path / "workspace"
    if filesystem.redirect(owner) or filesystem.redirect(path / "manifest.key"):
        raise ValueError("redirected recovery metadata")
    if create and not owner.exists():
        with owner.open("x") as f:
            f.write(binding)
            f.flush()
            os.fsync(f.fileno())
    if owner.read_text() != binding:
        raise ValueError("recovery keys belong to another workspace location")
    return path


def retire(s, sid):
    configured = s.setting("recovery_guard")
    if configured:
        guard = guard_dir(s, configured)
        key = guard / sid
        if os.name == "nt" and key.exists():
            from .winfs import move

            retired = guard / (".retired-" + secrets.token_hex(16))
            move(key, retired)
            retired.unlink()
        else:
            key.unlink(missing_ok=True)
        sync_dir(guard)


def backup(s, target, keys):
    target = Path(target).expanduser().absolute()
    if target.exists() or target.is_symlink():
        raise ValueError("backup target must be a new file")
    # Persist this binding before creating any usable archive, so a crash can
    # never leave a published archive whose keys future revocations ignore.
    with s.tx():
        guard = guard_dir(s, keys, True)
        if target.resolve().is_relative_to(guard) or target.resolve().is_relative_to(
            s.directory.resolve()
        ):
            raise ValueError(
                "store the backup apart from recovery keys and the workspace"
            )
        s.setting_set("recovery_guard", str(guard))
        auth = create_secret(guard / "manifest.key")
    with (
        s.tx(),
        filesystem.staged_path(target.parent) as tmp,
    ):
        entries = []
        with zipfile.ZipFile(tmp, "w") as archive:
            for row in s.db.execute("SELECT * FROM source ORDER BY id"):
                sid = row["id"]
                meta = s.open(sid, row["metadata"])
                parts = [
                    s.open(r["id"], r["body"])
                    for r in s.db.execute(
                        "SELECT * FROM span WHERE source=? ORDER BY pos", (sid,)
                    )
                ]
                key = create_secret(guard / sid)
                nonce = secrets.token_bytes(12)
                blob = nonce + AESGCM(key).encrypt(
                    nonce, canonical([meta, parts]), sid.encode()
                )
                archive.writestr(sid, blob)
                entries.append([sid, row["version"], hashlib.sha256(blob).hexdigest()])
            manifest = canonical({"format": 1, "entries": entries})
            archive.writestr("manifest", manifest)
            archive.writestr("signature", hmac.digest(auth, manifest, "sha256"))
        with tmp.open("r+b") as stream:
            os.fsync(stream.fileno())
        filesystem.publish(tmp, target)
        return {
            "archive": str(target),
            "sources": len(entries),
            "recovery_keys": str(guard),
        }


def restore(s, archive_path, keys):
    guard = guard_dir(s, keys)
    with zipfile.ZipFile(archive_path) as archive, s.tx():
        if s.db.execute(
            "SELECT 1 FROM source UNION ALL SELECT 1 FROM run UNION ALL SELECT 1 FROM erased LIMIT 1"
        ).fetchone():
            raise ValueError("restore requires an empty, offline workspace")
        manifest = archive.read("manifest")
        if not hmac.compare_digest(
            archive.read("signature"),
            hmac.digest((guard / "manifest.key").read_bytes(), manifest, "sha256"),
        ):
            raise ValueError("backup manifest authentication failed")
        data = json.loads(manifest)
        if data.get("format") != 1:
            raise ValueError("unsupported backup format")
        s.setting_set("recovery_guard", str(guard))
        s.setting_set("learning", "off")
        restored = 0
        retired = 0
        for sid, version, checksum in data["entries"]:
            if (
                not re.fullmatch("[0-9a-f]{32}", sid)
                or not isinstance(version, int)
                or version < 1
            ):
                raise ValueError("invalid source revision in manifest")
            blob = archive.read(sid)
            if hashlib.sha256(blob).hexdigest() != checksum:
                raise ValueError("backup content was modified")
            if filesystem.redirect(guard / sid):
                raise ValueError("redirected recovery key")
            if not (guard / sid).exists():
                retired += 1
                continue
            try:
                plain = AESGCM((guard / sid).read_bytes()).decrypt(
                    blob[:12], blob[12:], sid.encode()
                )
            except InvalidTag:
                # Source revised and backed up again with a replacement key.
                retired += 1
                continue
            meta, parts = json.loads(plain)
            s.ingest(
                meta["name"],
                parts,
                meta["identity"],
                False,
                meta["kind"],
                recovered=(sid, version),
            )
            restored += 1
        return {
            "restored_private_sources": restored,
            "retired_revisions_skipped": retired,
        }


def doctor(s):
    with s.tx():
        integrity = s.db.execute("PRAGMA quick_check").fetchone()[0]
        foreign = s.db.execute("PRAGMA foreign_key_check").fetchone()
        if integrity != "ok" or foreign:
            raise ValueError("workspace integrity check failed")
        for r in s.db.execute("SELECT id,metadata FROM source"):
            s.open(r["id"], r["metadata"])
        for r in s.db.execute("SELECT id,body FROM span"):
            s.open(r["id"], r["body"])
        return {
            "integrity": "ok",
            "key_storage": s.key_storage,
            "sources": s.db.execute("SELECT count(*) FROM source").fetchone()[0],
            "spans": s.db.execute("SELECT count(*) FROM span").fetchone()[0],
            "runs": dict(s.db.execute("SELECT state,count(*) FROM run GROUP BY state")),
            "recovery_configured": bool(s.setting("recovery_guard")),
        }
