#!/bin/sh
# Install the Taset Neo command line (`taset`) for this user. Nothing is installed system-wide.
#
#   sh install.sh                 install from the public repository
#   TASET_SOURCE=. sh install.sh  install from a folder you have already downloaded
#
# It uses uv or pipx when you have one, and otherwise makes its own Python environment in
# ~/.taset-neo/cli and links `taset` into ~/.local/bin. Remove it with the matching uninstall
# (`uv tool uninstall taset`, `pipx uninstall taset`, or delete those two paths).
set -eu

SOURCE="${TASET_SOURCE:-https://github.com/shubhamjoshipromail-svg/taset/archive/refs/heads/main.tar.gz}"
EXTRAS=""
[ "$(uname -s)" = "Darwin" ] && EXTRAS="[keychain]"

say() { printf '%s\n' "$*"; }

python_ok() { "$1" -c 'import sys; raise SystemExit(sys.version_info < (3, 11))' 2>/dev/null; }

find_python() {
  for candidate in python3.13 python3.12 python3.11 python3; do
    if command -v "$candidate" >/dev/null 2>&1 && python_ok "$candidate"; then
      command -v "$candidate"; return 0
    fi
  done
  return 1
}

if [ "$(uname -s)" = "Darwin" ] && ! /usr/bin/xcode-select -p >/dev/null 2>&1; then
  say "Taset Neo needs Apple's command line tools (they bring the compiler it uses to read the screen)."
  say "Install them with:  xcode-select --install   (a few minutes, once), then run this again."
  exit 1
fi

RUN="taset"
case "$SOURCE" in
  git+*|http://*|https://*) SPEC="taset$EXTRAS @ $SOURCE" ;;
  *)     SPEC="$(cd "$SOURCE" && pwd)$EXTRAS" ;;
esac

if command -v uv >/dev/null 2>&1; then
  say "Installing with uv…"
  uv tool install --force "$SPEC"
elif command -v pipx >/dev/null 2>&1; then
  say "Installing with pipx…"
  pipx install --force "$SPEC"
else
  PYTHON="$(find_python)" || {
    say "Taset Neo needs Python 3.11 or later, and this computer's python3 is older or missing."
    say "Install one (for example from https://www.python.org/downloads/), then run this again."
    exit 1
  }
  HOME_DIR="${TASET_CLI_HOME:-$HOME/.taset-neo/cli}"
  BIN_DIR="${TASET_BIN_DIR:-$HOME/.local/bin}"
  say "Installing into $HOME_DIR with $PYTHON…"
  "$PYTHON" -m venv "$HOME_DIR"
  "$HOME_DIR/bin/python" -m pip install --quiet --upgrade pip
  "$HOME_DIR/bin/python" -m pip install --quiet --upgrade "$SPEC"
  mkdir -p "$BIN_DIR"
  ln -sf "$HOME_DIR/bin/taset" "$BIN_DIR/taset"
  case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) RUN="$BIN_DIR/taset"
       say ""
       say "To type just 'taset' from now on, run this once and open a new terminal window:"
       say "  echo 'export PATH=\"$BIN_DIR:\$PATH\"' >> ~/.zprofile" ;;
  esac
fi

say ""
say "Installed. Start it with:"
say ""
say "  $RUN"
say ""
say "It explains what is recorded and asks before recording anything."
say "  taset reset     erases everything it remembers, in one command"
say "  taset --help    lists every command"
