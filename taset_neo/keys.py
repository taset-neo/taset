"""Workspace key envelopes and optional operator-supplied wrapping keys."""

import base64
import os
import secrets
import stat
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import filesystem

PREFIX = b"TASET-WRAPPED-1\n"


def wrapping_key():
    name = os.environ.get("TASET_WRAPPING_KEY_FILE")
    if not name:
        raise ValueError("this workspace requires TASET_WRAPPING_KEY_FILE")
    path = Path(name).expanduser()
    filesystem.reject_reparse_chain(path)
    meta = path.lstat()
    if not stat.S_ISREG(meta.st_mode) or not filesystem.is_private(path):
        raise ValueError("wrapping key must be a private regular file")
    key = path.read_bytes()
    if len(key) != 32:
        raise ValueError("wrapping key must contain exactly 32 random bytes")
    return key


def keychain_key(account, create=False):
    try:
        from keyring.backends.macOS import Keyring

        backend = Keyring()
        value = backend.get_password("Taset Neo", account)
        if value is None and create:
            value = base64.b64encode(secrets.token_bytes(32)).decode()
            backend.set_password("Taset Neo", account, value)
        if not value:
            raise ValueError("workspace wrapping key is absent")
        return base64.b64decode(value, validate=True)
    except Exception as exc:
        raise ValueError(
            "macOS Keychain unavailable; unlock it and install taset-neo[keychain]"
        ) from exc


def wrap(directory, key, mode):
    if mode == "dpapi":
        if os.name != "nt":
            raise ValueError("DPAPI requires Windows")
        from .winfs import dpapi

        return PREFIX + b"dpapi/\n" + dpapi(key, directory.name)
    account = secrets.token_hex(16) if mode == "keychain" else ""
    identity = f"{mode}/{account}".encode()
    master = keychain_key(account, True) if mode == "keychain" else wrapping_key()
    nonce = secrets.token_bytes(12)
    data = AESGCM(master).encrypt(nonce, key, directory.name.encode() + b"/" + identity)
    return PREFIX + identity + b"\n" + nonce + data


def load(directory):
    keyfile = directory / "workspace.key"
    if not keyfile.exists():
        if (directory / "memory.db").exists():
            raise ValueError("workspace key missing; use isolated recovery")
        key = secrets.token_bytes(32)
        data = (
            wrap(directory, key, "file")
            if os.getenv("TASET_WRAPPING_KEY_FILE")
            else (wrap(directory, key, "dpapi") if os.name == "nt" else key)
        )
        with filesystem.staged_path(directory) as temp:
            with temp.open("wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            try:
                filesystem.publish(temp, keyfile)
            except FileExistsError:
                pass
    st = keyfile.lstat()
    if not stat.S_ISREG(st.st_mode) or not filesystem.is_private(keyfile):
        raise ValueError("unsafe workspace key permissions")
    data = keyfile.read_bytes()
    if len(data) == 32:
        return data, "owner-file"
    if not data.startswith(PREFIX):
        raise ValueError("invalid workspace key envelope")
    identity, blob = data[len(PREFIX) :].split(b"\n", 1)
    mode, account = identity.decode().split("/", 1)
    if mode == "dpapi":
        if os.name != "nt":
            raise ValueError(
                "restore using the Windows account that protected this workspace"
            )
        from .winfs import dpapi

        return dpapi(blob, directory.name, decrypt=True), mode
    if mode not in ("keychain", "file"):
        raise ValueError("unknown wrapping key provider")
    master = keychain_key(account) if mode == "keychain" else wrapping_key()
    try:
        key = AESGCM(master).decrypt(
            blob[:12], blob[12:], directory.name.encode() + b"/" + identity
        )
    except InvalidTag as exc:
        raise ValueError("cannot unlock this workspace with the supplied key") from exc
    return key, mode


def protect(s, mode):
    with s.tx():
        data = wrap(s.directory, s.key, mode)
        with filesystem.staged_path(s.directory) as temp:
            with temp.open("wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            filesystem.publish(temp, s.directory / "workspace.key", replace=True)
    return {"key_storage": mode}
