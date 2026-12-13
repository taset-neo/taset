"""Packaged apps ship compiled Swift helpers; source installs use Apple's toolchain.

A Terminal install has only the Swift sources. The window reader runs every few seconds, so it is
compiled once (a few seconds) and kept in the person's cache folder; a changed source compiles again.
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

NO_PERMISSION = 3  # a helper's exit code when macOS has not allowed Taset to read the screen
COMPILED = {"window"}  # helpers worth compiling for a source install; the rest run rarely
TOOLS_TEXT = ("Reading the screen needs Apple's command line tools, which this Mac does not have yet. "
              "Install them with: xcode-select --install  (a few minutes, once), then try again.")
BUILD_TEXT = ("The screen reader could not be built on this Mac, so nothing can be recorded yet. This is usually "
              "fixed by updating Apple's command line tools (xcode-select --install) or accepting their licence "
              "(sudo xcodebuild -license accept). What the compiler said: ")
_TOOLS = None
_BUILD_ERROR = ""


def cache_dir():
    return Path(os.environ.get("TASET_HELPER_CACHE") or Path.home() / "Library/Caches/taset-neo/helpers")


def tools_installed(run=subprocess.run):
    """Whether Apple's compiler is on this Mac. Asking /usr/bin/swift directly would pop an install window."""
    global _TOOLS
    if _TOOLS is None:
        try:
            _TOOLS = run(["/usr/bin/xcode-select", "-p"], capture_output=True, timeout=10).returncode == 0
        except (OSError, subprocess.SubprocessError):
            _TOOLS = False
    return _TOOLS


def compiled(name, source, build=True, run=subprocess.run):
    """The compiled copy of one helper for this exact source, building it when asked. None if it cannot be built."""
    digest = hashlib.sha256(Path(source).read_bytes()).hexdigest()[:16]
    folder = cache_dir()
    output = folder / f"{name}-{digest}"
    if output.is_file() and os.access(output, os.X_OK):
        return output
    if not build:
        return None
    global _BUILD_ERROR
    try:
        folder.mkdir(parents=True, exist_ok=True)
        staged = folder / f"{name}-{digest}.{os.getpid()}.tmp"
        done = run(["/usr/bin/xcrun", "swiftc", "-O", str(source), "-o", str(staged)],
                   capture_output=True, text=True, timeout=600)
        if done.returncode or not staged.is_file():
            staged.unlink(missing_ok=True)
            _BUILD_ERROR = " ".join(str(getattr(done, "stderr", "") or "").split())[-400:] or "no message"
            return None
        staged.replace(output)
        for old in folder.glob(f"{name}-*"):  # copies built from older sources
            if old != output:
                old.unlink(missing_ok=True)
    except (OSError, subprocess.SubprocessError) as error:
        _BUILD_ERROR = str(error)[-400:]
        return None
    return output


def prepare(name="window"):
    """Get one helper ready before it is first needed. {"ready", "compiled", "error"}; never raises."""
    if sys.platform != "darwin":
        return {"ready": False, "compiled": False, "error": "screen reading from a terminal requires macOS"}
    try:
        words = command(name)
    except ValueError as error:
        return {"ready": False, "compiled": False, "error": str(error)}
    built = words[0] != "/usr/bin/swift"
    if name in COMPILED and not built:  # the slow fallback would fail the same way, silently, at every reading
        return {"ready": False, "compiled": False, "error": BUILD_TEXT + _BUILD_ERROR}
    return {"ready": True, "compiled": built, "error": None}


def command(name):
    binary = Path(__file__).with_name("helpers") / name
    if binary.is_file():
        return [str(binary)]
    source = Path(__file__).with_name(name + ".swift")
    if not source.is_file():
        raise ValueError(f"macOS {name} helper is missing")
    if not tools_installed():
        raise ValueError(TOOLS_TEXT)
    if name in COMPILED:
        built = compiled(name, source)
        if built:
            return [str(built)]
    return ["/usr/bin/swift", str(source)]


def run(name, *args, timeout=30):
    """Run a helper that prints one JSON value. PermissionError when macOS refused the screen."""
    if sys.platform != "darwin":
        raise ValueError(f"the {name} helper requires macOS")
    try:
        proc = subprocess.run([*command(name), *map(str, args)], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"macOS took too long to answer the {name} helper") from error
    message = proc.stderr.strip()[-1200:]
    if proc.returncode == NO_PERMISSION:
        raise PermissionError(message or "macOS has not allowed Taset to read the screen")
    if proc.returncode:
        raise ValueError(message or f"the {name} helper failed")
    return json.loads(proc.stdout)
