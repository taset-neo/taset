"""Win32 filesystem primitives used by the workspace service on local NTFS."""

import ctypes as C
import msvcrt
import os
from contextlib import contextmanager, ExitStack
from ctypes import wintypes as W
from functools import lru_cache
from pathlib import Path

kernel = C.WinDLL("kernel32", use_last_error=True)
adv = C.WinDLL("advapi32", use_last_error=True)
P = C.c_void_p
PP = C.POINTER(P)
DWORD = W.DWORD


def bind(library, name, restype, *arguments):
    func = getattr(library, name)
    func.argtypes = arguments
    func.restype = restype
    return func


close = bind(kernel, "CloseHandle", W.BOOL, W.HANDLE)
free = bind(kernel, "LocalFree", P, P)
get_process = bind(kernel, "GetCurrentProcess", W.HANDLE)
open_token = bind(adv, "OpenProcessToken", W.BOOL, W.HANDLE, DWORD, PP)
token_info = bind(
    adv, "GetTokenInformation", W.BOOL, W.HANDLE, DWORD, P, DWORD, C.POINTER(DWORD)
)
sid_string = bind(adv, "ConvertSidToStringSidW", W.BOOL, P, PP)
descriptor = bind(
    adv,
    "ConvertStringSecurityDescriptorToSecurityDescriptorW",
    W.BOOL,
    W.LPCWSTR,
    DWORD,
    PP,
    P,
)
get_security = bind(
    adv, "GetNamedSecurityInfoW", DWORD, W.LPCWSTR, DWORD, DWORD, PP, PP, PP, PP, PP
)
get_ace = bind(adv, "GetAce", W.BOOL, P, DWORD, PP)
create_dir = bind(kernel, "CreateDirectoryW", W.BOOL, W.LPCWSTR, P)
create_file = bind(
    kernel, "CreateFileW", W.HANDLE, W.LPCWSTR, DWORD, DWORD, P, DWORD, DWORD, P
)
move_file = bind(kernel, "MoveFileExW", W.BOOL, W.LPCWSTR, W.LPCWSTR, DWORD)


def checked(result):
    if not result:
        raise C.WinError(C.get_last_error())
    return result


def sid_text(pointer):
    buf = P()
    checked(sid_string(pointer, C.byref(buf)))
    try:
        return C.wstring_at(buf)
    finally:
        free(buf)


@lru_cache(maxsize=1)
def user_sid():
    token = P()
    checked(open_token(get_process(), 0x0008, C.byref(token)))
    try:
        size = DWORD()
        token_info(token, 1, None, 0, C.byref(size))
        buf = C.create_string_buffer(size.value)
        checked(token_info(token, 1, buf, size, C.byref(size)))
        return sid_text(P.from_buffer(buf).value)
    finally:
        close(token)


class SecurityAttributes(C.Structure):
    _fields_ = [("length", DWORD), ("descriptor", P), ("inherit", W.BOOL)]


def mkdir(path):
    # Set the protected, inheritable DACL at creation, before any content exists.
    dacl = f"D:P(A;OICI;FA;;;{user_sid()})(A;OICI;FA;;;SY)"
    sd = P()
    checked(descriptor(dacl, 1, C.byref(sd), None))
    try:
        attrs = SecurityAttributes(C.sizeof(SecurityAttributes), sd, False)
        if not create_dir(str(path), C.byref(attrs)):
            error = C.get_last_error()
            if error != 183:
                raise C.WinError(error)
    finally:
        free(sd)


def private_acl(path):
    trusted = {user_sid(), "S-1-5-18", "S-1-5-32-544"}
    owner, dacl, sd = P(), P(), P()
    err = get_security(
        str(path), 1, 0x5, C.byref(owner), None, C.byref(dacl), None, C.byref(sd)
    )
    if err:
        raise C.WinError(err)
    try:
        if not dacl.value or sid_text(owner) not in trusted:
            return False
        # ACL header: byte revision, byte reserved, WORD size, WORD ace count.
        count = C.c_ushort.from_address(dacl.value + 4).value
        for i in range(count):
            ace = P()
            checked(get_ace(dacl, i, C.byref(ace)))
            kind = C.c_ubyte.from_address(ace.value).value
            if kind == 1:  # ACCESS_DENIED_ACE cannot grant access.
                continue
            # Unknown/object/callback ACEs require a full access evaluation.
            if kind != 0 or sid_text(ace.value + 8) not in trusted:
                return False
        return True
    finally:
        free(sd)


class HandleInfo(C.Structure):
    _fields_ = [
        ("attributes", DWORD),
        ("created", W.FILETIME),
        ("accessed", W.FILETIME),
        ("written", W.FILETIME),
        ("volume", DWORD),
        ("size_hi", DWORD),
        ("size_lo", DWORD),
        ("links", DWORD),
        ("index_hi", DWORD),
        ("index_lo", DWORD),
    ]


get_info = bind(
    kernel, "GetFileInformationByHandle", W.BOOL, W.HANDLE, C.POINTER(HandleInfo)
)
INVALID_HANDLE = P(-1).value


def open_checked(path, directory):
    # OPEN_REPARSE_POINT inspects the named object. Deny sharing DELETE while
    # traversing the directory chain or reading a file, pinning its identity.
    handle = create_file(
        str(path),
        0x80 if directory else 0x80000000,
        3,
        None,
        3,
        0x00200000 | (0x02000000 if directory else 0),
        None,
    )
    if handle == INVALID_HANDLE:
        raise C.WinError(C.get_last_error())
    try:
        info = HandleInfo()
        checked(get_info(handle, C.byref(info)))
        if info.attributes & 0x400 or bool(info.attributes & 0x10) != directory:
            raise ValueError("refusing reparse point or unexpected file type")
        return handle, info
    except BaseException:
        close(handle)
        raise


@contextmanager
def pinned_folder(path):
    path = Path(os.path.abspath(path))
    if path.drive.startswith("\\\\") or not path.drive:
        raise ValueError("select a local Windows folder")
    with ExitStack() as stack:
        for ancestor in [*reversed(path.parents), path]:
            handle, info = open_checked(ancestor, True)
            stack.callback(close, handle)
        # Prefixes prevent SQLite integer-affinity conversion of unsigned IDs.
        yield ("v" + str(info.volume), "i" + str((info.index_hi << 32) | info.index_lo))


def watched_stream(path):
    handle, _ = open_checked(path, False)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        close(handle)
        raise
    try:
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def move(source, target, replace=False):
    # MOVEFILE_WRITE_THROUGH, optionally MOVEFILE_REPLACE_EXISTING.
    checked(move_file(str(source), str(target), 8 | int(replace)))


class DataBlob(C.Structure):
    _fields_ = [("length", DWORD), ("data", P)]


def dpapi(data, workspace, *, decrypt=False):
    """Use the current user's DPAPI profile, with workspace-specific entropy."""
    crypt = C.WinDLL("crypt32", use_last_error=True)
    func = bind(
        crypt,
        "CryptUnprotectData" if decrypt else "CryptProtectData",
        W.BOOL,
        C.POINTER(DataBlob),
        P,
        C.POINTER(DataBlob),
        P,
        P,
        DWORD,
        C.POINTER(DataBlob),
    )
    source = C.create_string_buffer(data)
    entropy = workspace.encode("utf-8")
    extra = C.create_string_buffer(entropy)
    src = DataBlob(len(data), C.cast(source, P))
    context = DataBlob(len(entropy), C.cast(extra, P))
    out = DataBlob()
    checked(func(C.byref(src), None, C.byref(context), None, None, 1, C.byref(out)))
    try:
        return C.string_at(out.data, out.length)
    finally:
        C.memset(out.data, 0, out.length)
        free(out.data)
