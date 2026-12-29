"""The one-line Terminal install, run the way a Mac's Terminal runs it: /bin/sh with an English UTF-8 locale."""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "open-source" / "install.sh"
pytestmark = pytest.mark.skipif(os.name == "nt" or not SCRIPT.is_file(), reason="needs sh and the install script")

FAKE_PYTHON = """#!/bin/sh
case "$1 $2" in
  "-m venv") mkdir -p "$3/bin"; cp "$0" "$3/bin/python"; printf '#!/bin/sh\\n' > "$3/bin/taset"; chmod +x "$3/bin/taset" ;;
esac
exit 0
"""


def test_installs_without_uv_or_pipx_in_a_utf8_terminal(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    python = tools / "python3.13"
    python.write_text(FAKE_PYTHON)
    python.chmod(0o755)
    env = {"PATH": f"{tools}:/usr/bin:/bin", "HOME": str(tmp_path), "LANG": "en_US.UTF-8", "TASET_SOURCE": str(tmp_path)}
    done = subprocess.run(["/bin/sh", str(SCRIPT)], env=env, capture_output=True, text=True, encoding="utf-8")
    if "Apple's command line tools" in done.stdout:
        pytest.skip("needs Apple's command line tools")
    assert done.returncode == 0, done.stderr
    assert "Installed. Start it with:" in done.stdout
    assert (tmp_path / ".local/bin/taset").exists()


def test_no_variable_runs_into_a_non_ascii_character():
    # macOS's /bin/sh reads "$NAME…" as a variable called "NAME…" and stops
    assert not re.findall(r"\$[A-Za-z_][A-Za-z0-9_]*[^\x00-\x7f]", SCRIPT.read_text(encoding="utf-8"))
