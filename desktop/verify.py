"""Open the packaged window and exercise its companion CLI in an isolated workspace."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def too_new(app, minimum, exceptions=()):
    """Mach-O files in the bundle built for a newer macOS than the app's minimum (they would not start)."""
    def version(text):
        return tuple(int(x) for x in text.split("."))
    out = []
    for path in Path(app).rglob("*"):
        if not path.is_file() or path.is_symlink() or path.name in exceptions:
            continue
        with path.open("rb") as f:
            if f.read(4) not in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):
                continue
        load = subprocess.run(["otool", "-l", str(path)], capture_output=True, text=True).stdout.split()
        found = [load[i + 1] for i, word in enumerate(load[:-1]) if word == "minos"]
        if found and version(found[0]) > version(minimum):
            out.append(f"{path.name} needs macOS {found[0]}")
    return out


def verify(folder):
    windows = sys.platform == "win32"
    suffix = ".exe" if windows else ""
    gui = folder / ("Taset Neo" + suffix)
    cli = folder / ("taset-cli" + suffix)
    if sys.platform == "darwin":
        # A background-only bundle can never become the frontmost app, so Spotlight/Dock launches would not focus the window.
        import plistlib
        info = plistlib.loads((folder.parent / "Info.plist").read_bytes())
        assert not info.get("LSBackgroundOnly") and not info.get("LSUIElement"), "the desktop app must be a regular foreground app"
        minimum = info.get("LSMinimumSystemVersion")
        assert minimum, "Info.plist must declare LSMinimumSystemVersion"
        newer = too_new(folder.parent.parent, minimum)
        assert not newer, f"built for a newer macOS than {minimum}: {newer}"
    with tempfile.TemporaryDirectory(prefix="taset desktop ") as tmp:
        home = Path(tmp) / "private workspace"
        args = [str(cli), "--home", str(home)]
        subprocess.run([*args, "note", "Build check", "Larch closes Friday"], check=True)
        resp = subprocess.check_output([*args, "context", "Larch"], text=True)
        assert json.loads(resp)["items"][0]["text"] == "Larch closes Friday"
        # The packaged server must start for an agent and expose the day-level tools.
        check = json.loads(subprocess.check_output([*args, "connect", "codex", "--check"], text=True, timeout=90))
        assert check["server"]["ok"], check["server"]
        assert {"context_search", "timeline_day", "recap_day", "evidence_around"} <= set(check["server"]["tools"])
        assert json.loads(subprocess.check_output([*args, "timeline", "--days"], text=True)) == []
        assert json.loads(subprocess.check_output([*args, "recap", "today"], text=True))["status"] == "empty"
        assert json.loads(subprocess.check_output([*args, "health"], text=True))["summary"]["total"] == 0
        # Agent and enterprise surfaces: terminal brief is shared-only and logged; report and policy work packaged.
        subprocess.run([*args, "note", "Shared check", "Spruce ships Monday", "--share-with-agent"], check=True)
        brief = subprocess.check_output([*args, "brief", "Spruce"], text=True)
        assert "Spruce ships Monday" in brief and "<taset_context" in brief, brief
        assert json.loads(subprocess.check_output([*args, "audit", "--verify"], text=True)) == {"ok": True, "entries": 1}
        assert "Where data is stored" in subprocess.check_output([*args, "trust", "--markdown"], text=True)
        assert "agents" in json.loads(subprocess.check_output([*args, "policy", "show"], text=True))
        assert "memory_status" in check["server"]["tools"]
        # Storage: recordings are kept forever unless the owner chooses, and a new workspace is already compact.
        assert json.loads(subprocess.check_output([*args, "keep", "status"], text=True))["keep_days"] == 0
        assert json.loads(subprocess.check_output([*args, "compact"], text=True))["index_rebuilt"] is False
        # In-app agents, simulator and usage signals work packaged.
        listing = subprocess.check_output([*args, "chat"], text=True)
        assert ("Claude Code" in listing and "Hermes" in listing) or "more agents are supported" in listing, listing
        sim = json.loads(subprocess.check_output([*args, "--workspace", "sim", "simulate", "finance", "--days", "4"],
                                                 text=True, timeout=120))
        assert sim["score"]["found_routines"] and not sim["score"]["unplanted_recommendations"], sim["score"]
        shown = json.loads(subprocess.check_output([*args, "--workspace", "sim", "signals", "--days", "5"], text=True))
        assert shown["body"]["schema"] == "taset.signals" and "Invoice" not in json.dumps(shown)
        output = Path(tmp) / "window.png"
        subprocess.run([str(gui), "--home", str(home), "--smoke-screenshot", str(output)],
                       timeout=60, check=True, env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
        assert output.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        print("Packaged CLI and desktop window passed using the same temporary store.")


if __name__ == "__main__":
    default = ("dist/Taset Neo" if sys.platform == "win32"
               else "dist/Taset Neo.app/Contents/MacOS")
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path, nargs="?", default=Path(default))
    verify(p.parse_args().folder.resolve())
