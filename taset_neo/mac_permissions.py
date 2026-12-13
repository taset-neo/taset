"""macOS privacy permissions for this process: check, request (adds Taset to the list), open the pane.

Checks run in the app's own process, so they reflect what macOS granted to Taset itself (or to
the terminal when run from source). Nothing here grants anything: the person flips the switch.
"""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path

PANES = {
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "screen": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
}


def _lib(path):
    try:
        return ctypes.CDLL(path)
    except OSError:
        return None


def accessibility():
    if sys.platform != "darwin":
        return True
    lib = _lib("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
    if not lib:
        return False
    lib.AXIsProcessTrusted.restype = ctypes.c_bool
    return bool(lib.AXIsProcessTrusted())


def screen():
    if sys.platform != "darwin":
        return True
    lib = _lib("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    if not lib:
        return False
    lib.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
    return bool(lib.CGPreflightScreenCaptureAccess())


def status():
    return {"accessibility": accessibility(), "screen": screen()}


def request_accessibility():
    """Show macOS's own prompt, which also adds Taset (switched off) to the Accessibility list."""
    if sys.platform != "darwin":
        return True
    ax = _lib("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
    cf = _lib("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    if not ax or not cf:
        return False
    vp = ctypes.c_void_p
    key = vp.in_dll(ax, "kAXTrustedCheckOptionPrompt")
    true = vp.in_dll(cf, "kCFBooleanTrue")
    cf.CFDictionaryCreate.restype = vp
    cf.CFDictionaryCreate.argtypes = [vp, ctypes.POINTER(vp), ctypes.POINTER(vp), ctypes.c_long, vp, vp]
    keys = (vp * 1)(key)
    values = (vp * 1)(true)
    options = cf.CFDictionaryCreate(None, keys, values, 1,
                                    ctypes.addressof(vp.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")),
                                    ctypes.addressof(vp.in_dll(cf, "kCFTypeDictionaryValueCallBacks")))
    ax.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool
    ax.AXIsProcessTrustedWithOptions.argtypes = [vp]
    try:
        return bool(ax.AXIsProcessTrustedWithOptions(options))
    finally:
        cf.CFRelease.argtypes = [vp]
        cf.CFRelease(options)


def request_screen():
    """Ask once (macOS shows its prompt the first time and adds Taset to the Screen Recording list)."""
    if sys.platform != "darwin":
        return True
    lib = _lib("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    if not lib:
        return False
    lib.CGRequestScreenCaptureAccess.restype = ctypes.c_bool
    return bool(lib.CGRequestScreenCaptureAccess())


def app_bundle():
    """The running Taset Neo.app, or None when running from source."""
    for parent in Path(sys.executable).resolve().parents:
        if parent.suffix == ".app":
            return parent
    return None


def holder_name():
    """What the person looks for in System Settings' list."""
    bundle = app_bundle()
    if bundle:
        return bundle.stem
    import os
    term = os.environ.get("TERM_PROGRAM", "")
    if os.environ.get("TMUX") or os.environ.get("SSH_CONNECTION"):
        return "the terminal app you opened this in"  # the name in TERM_PROGRAM may be another program's
    if term == "vscode":  # VS Code, Cursor and Windsurf all say "vscode"
        return "your editor (VS Code, Cursor, …)"
    if os.environ.get("TERM") == "xterm-kitty":
        return "kitty"
    return {"Apple_Terminal": "Terminal", "iTerm.app": "iTerm", "WarpTerminal": "Warp", "ghostty": "Ghostty",
            "WezTerm": "WezTerm", "Hyper": "Hyper", "Tabby": "Tabby", "alacritty": "Alacritty",
            "zed": "Zed"}.get(term, "Alacritty" if os.environ.get("ALACRITTY_WINDOW_ID") else "your terminal app")


def pane_name(kind):
    """The list's name in System Settings. macOS 27 renamed Accessibility to Device Control and Data Access."""
    if kind == "screen":
        return "Screen Recording"
    import platform
    try:
        major = int((platform.mac_ver()[0] or "0").split(".")[0])
    except ValueError:
        major = 0
    return "Device Control and Data Access" if major >= 27 else "Accessibility"


SERVICES = {"accessibility": "Accessibility", "screen": "ScreenCapture"}
BUNDLE_ID = "dev.taset.neo"


def reset(kind):
    """Forget Taset's entry in one privacy list, so a stale one from an older copy stops getting in the way.

    macOS keeps an entry per signed copy of the app. After an update the old entry can stay in the list,
    switched on, while the running copy is refused. Removing it lets macOS add the running copy fresh;
    the person still turns the switch on themselves.
    """
    import subprocess
    if sys.platform != "darwin" or app_bundle() is None:
        raise ValueError("only the installed Taset app can reset its own entry")
    subprocess.run(["/usr/bin/tccutil", "reset", SERVICES[kind], BUNDLE_ID],
                   check=True, capture_output=True, timeout=10)
