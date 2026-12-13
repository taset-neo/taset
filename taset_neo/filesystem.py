"""Private storage and durable publication across POSIX and Windows."""

import os
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


def redirect(path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(st.st_mode) or bool(
        getattr(st, "st_file_attributes", 0) & 0x400
    )


def reject_reparse_chain(path):
    if os.name == "nt":
        path = Path(os.path.abspath(path))
        if path.drive.startswith("\\\\") or any(
            redirect(part) for part in [*path.parents, path]
        ):
            raise ValueError(
                "workspace storage requires a local path without reparse points"
            )


def is_private(path):
    if redirect(path):
        return False
    if os.name == "nt":
        from .winfs import private_acl

        return private_acl(path)
    return not bool(path.stat().st_mode & 0o077)


def private_directory(path):
    reject_reparse_chain(path)
    if os.name == "nt":
        from .winfs import mkdir

        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            mkdir(path)
    else:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.is_dir() or not is_private(path):
        raise ValueError("workspace storage directory must be private")


def sync_directory(path):
    # Windows callers publish through MoveFileExW with WRITE_THROUGH. An
    # ordinary user cannot fsync an NTFS directory using the POSIX interface.
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


@contextmanager
def staged_path(directory):
    fd, name = tempfile.mkstemp(dir=directory, prefix=".taset-stage-")
    os.close(fd)
    path = Path(name)
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


def publish(source, target, replace=False):
    """Publish a closed, flushed staging file; by default require a new name."""
    if os.name == "nt":
        from .winfs import move

        move(source, target, replace)
    elif replace:
        os.replace(source, target)
    else:
        os.link(source, target)
    sync_directory(target.parent)


def publish_link(source, target):
    # The original stage must survive publication for crash reconciliation.
    if os.name == "nt":
        tmp = target.parent / (".link-" + uuid4().hex)
        os.link(source, tmp)
        try:
            publish(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
    else:
        os.link(source, target)
        sync_directory(target.parent)
