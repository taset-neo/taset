# Build from either platform with pyinstaller neo/desktop/Taset.spec.
from pathlib import Path
import sys
import subprocess
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

here = Path(SPECPATH)
assets = collect_data_files("taset_neo")
binaries = []
# The oldest macOS the app starts on. PySide6 6.12's bindings are built for macOS 26; an older Mac needs an
# older PySide6 (and this lowered) first. verify.py checks every binary in the bundle against it.
MINIMUM_MACOS = "26.0"
if sys.platform == "darwin":
    compiled = Path(workpath) / "swift-helpers"
    compiled.mkdir(parents=True, exist_ok=True)
    # Without -target, swiftc builds for the build Mac's own macOS, and older Macs refuse to start the helper
    # (screen reading then fails).
    for name in ("window", "extract", "embed", "meeting"):
        output = compiled / name
        target = "arm64-apple-macos" + MINIMUM_MACOS
        subprocess.run(["xcrun", "swiftc", "-O", "-target", target,
                        str(here.parent / "taset_neo" / (name + ".swift")), "-o", str(output)], check=True)
        binaries.append((str(output), "taset_neo/helpers"))
a = Analysis(
    [str(here / "window.py"), str(here / "terminal.py")],
    pathex=[str(here.parent)],
    binaries=binaries,
    datas=assets + copy_metadata("mcp"),
    excludes=["tkinter", "IPython", "pytest", "numpy", "scipy", "matplotlib"],
)
pyz = PYZ(a.pure)
hooks = [item for item in a.scripts if item[0] not in {"window", "terminal"}]
def executable(entry, name, console):
    scripts = hooks + [item for item in a.scripts if item[0] == entry]
    return EXE(pyz, scripts, exclude_binaries=True, name=name, console=console,
               icon=str(here / ("Mira.icns" if sys.platform == "darwin" else "Mira.ico")),
               upx=False)
window = executable("window", "Taset Neo", False)
cli = executable("terminal", "taset-cli", True)
folder = COLLECT(window, cli, a.binaries, a.datas, name="Taset Neo", upx=False)
if sys.platform == "darwin":
    app = BUNDLE(folder, name="Taset Neo.app", icon=str(here / "Mira.icns"),
                 bundle_identifier="dev.taset.neo",
                 info_plist={"CFBundleShortVersionString":"0.7.4",
                             "LSMinimumSystemVersion":MINIMUM_MACOS,
                             "LSApplicationCategoryType":"public.app-category.productivity",
                             "LSBackgroundOnly":False,
                             "NSHighResolutionCapable":True,
                             "NSMicrophoneUsageDescription":"Record your microphone only during a meeting you start.",
                             "NSSpeechRecognitionUsageDescription":"Transcribe recordings you select into your private workspace."})
