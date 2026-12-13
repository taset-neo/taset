"""The Mac installer: replaces the app, keeps the previous version, and does not pile up old copies."""
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "desktop" / "install-mac.swift"
pytestmark = pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("xcrun"), reason="needs macOS and Swift")


def fake_app(folder, version):
    """A signed stand-in for Taset Neo.app, zipped the way the disk image carries it."""
    app = folder / "Taset Neo.app"
    shutil.rmtree(app, ignore_errors=True)
    (app / "Contents/MacOS").mkdir(parents=True)
    shutil.copy("/usr/bin/true", app / "Contents/MacOS/Taset Neo")
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({
        "CFBundleIdentifier": "dev.taset.neo", "CFBundleExecutable": "Taset Neo", "CFBundleName": "Taset Neo",
        "CFBundlePackageType": "APPL", "CFBundleShortVersionString": version}))
    subprocess.run(["codesign", "--force", "--sign", "-", str(app)], check=True, capture_output=True)
    subprocess.run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(app), str(folder / "Taset Neo.zip")],
                   check=True)
    shutil.rmtree(app)


def test_updates_keep_only_the_two_newest_backups(tmp_path):
    image, applications, backups = tmp_path / "image", tmp_path / "Applications", tmp_path / "Backups"
    image.mkdir()
    applications.mkdir()
    tool = image / "install-tool"
    subprocess.run(["xcrun", "swiftc", "-O", str(SOURCE), "-o", str(tool)], check=True, capture_output=True)
    env = {**os.environ, "TASET_INSTALLER_BACKUPS": str(backups)}
    (backups / "notes").mkdir(parents=True)  # anything that is not one of its own backups is left alone
    for n in range(5):
        fake_app(image, f"0.0.{n}")
        done = subprocess.run([str(tool), str(applications)], env=env, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
    info = plistlib.loads((applications / "Taset Neo.app/Contents/Info.plist").read_bytes())
    assert info["CFBundleShortVersionString"] == "0.0.4"
    kept = [p for p in backups.iterdir() if p.name != "notes"]
    assert len(kept) == 2 and all((p / "Taset Neo.zip").is_file() for p in kept)
    assert (backups / "notes").is_dir()
