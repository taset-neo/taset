"""Open Taset at login (macOS), so recording carries on after a restart.

A per-user LaunchAgent opens the installed app in the background (``--background``: menu bar only,
no window). It is a plain file in ~/Library/LaunchAgents that the person turns on or off from
Settings; macOS lists it under Login Items. Nothing is loaded now: it takes effect at the next login.
"""

from __future__ import annotations

import plistlib
import sys
from pathlib import Path

LABEL = "dev.taset.neo.login"


def path(home=None):
    return Path(home or Path.home()) / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def available(bundle):
    return sys.platform == "darwin" and bundle is not None


def enabled(home=None):
    return path(home).is_file()


def set_enabled(on, bundle, home=None):
    """Write or remove the login agent for ``bundle`` (the installed Taset Neo.app)."""
    target = path(home)
    if not on:
        target.unlink(missing_ok=True)
        return False
    if bundle is None:
        raise ValueError("only the installed Taset app can open at login")
    target.parent.mkdir(parents=True, exist_ok=True)
    plist = {"Label": LABEL, "RunAtLoad": True, "ProcessType": "Interactive",
             "ProgramArguments": ["/usr/bin/open", "-g", "-a", str(bundle), "--args", "--background"]}
    target.write_bytes(plistlib.dumps(plist))
    target.chmod(0o644)
    return True
