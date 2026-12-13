"""Register a project-specific memory service using the agent's own CLI."""

import asyncio
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path


def frozen_cli():
    """The packaged command-line program, whether asked from it or from the desktop window."""
    here = Path(sys.executable)
    if here.stem == "taset-cli":
        return str(here)
    return str(here.with_name("taset-cli" + here.suffix))


def server_command(home, workspace):
    """The registration name and the exact command an agent runs to reach this workspace."""
    home = str(Path(home).expanduser().resolve())
    identity = json.dumps([home, workspace]).encode()
    name = "taset-neo-" + hashlib.sha256(identity).hexdigest()[:12]
    executable = ([frozen_cli()] if getattr(sys, "frozen", False)
                  else [sys.executable, "-m", "taset_neo.cli"])
    return name, [*executable, "--home", home, "--workspace", workspace, "mcp"]


def register(client, home, workspace, show=False, cwd=None):
    from .governance import require_client

    require_client(client)
    home = str(Path(home).expanduser().resolve())
    name, server = server_command(home, workspace)
    add = [client, "mcp", "add"]
    if client == "claude":
        add.extend(["--scope", "local"])
    add.extend([name, "--", *server])
    if show:
        return {"name": name, "command": shlex.join(add)}
    # Run the agent's command from wherever it lives, which may be outside this process's own PATH.
    env = cli_environment()
    program = find_cli(client, env)
    if not program:
        raise ValueError(f"{TITLES.get(client, client)}'s command line was not found on this computer. "
                         f"Install it, then connect again: {DOCS.get(client, '')}".rstrip(": "))
    add[0] = program
    lookup = [program, "mcp", "get", name]
    if client == "codex":
        lookup.append("--json")
    existing = subprocess.run(lookup, capture_output=True, text=True, cwd=cwd, env=env)
    if existing.returncode == 0:
        if client == "codex":
            config = json.loads(existing.stdout)
            transport = config["transport"]
            matches = (config.get("enabled", True) and transport.get("type") == "stdio"
                       and transport.get("command") == server[0]
                       and transport.get("args") == server[1:])
        else:
            # `claude mcp get` prints human-formatted text; args containing
            # spaces are indistinguishable from several args, so structural
            # identity cannot be established. Never overwrite, never claim a match.
            return {"name": name, "status": "already exists; not changed",
                    "verify": f"run `{client} mcp get {name}` and confirm it runs: "
                              + shlex.join(server)}
        if matches:
            return {"name": name, "status": "already connected"}
        raise ValueError(
            f"{TITLES.get(client, client)} is already connected to this memory through another copy of Taset "
            f"(for example the app), and that connection was left as it is. It keeps working. To point it at "
            f"this copy instead, run: {client} mcp remove {name}  and then connect again.")
    message = existing.stdout + existing.stderr
    if not any(f"No MCP server named {quote}{name}{quote}" in message for quote in ["'", '"']):
        raise ValueError(f"{client} could not read its MCP configuration: {message.strip()}")
    result = subprocess.run(add, capture_output=True, text=True, cwd=cwd, env=env)
    if result.returncode:
        raise ValueError(f"{client} registration failed: {result.stderr.strip()}")
    return {"name": name, "status": "registered"}


# ---------------------------------------------------------------- read-only inspection

DOCS = {"claude": "https://code.claude.com/docs/en/quickstart",
        "codex": "https://developers.openai.com/codex/cli/"}
TITLES = {"claude": "Claude Code", "codex": "Codex"}


_SHELL_PATH = None


def shell_path(timeout=4):
    """PATH as the person's own login shell sets it (once per run; empty if it cannot be read).

    A Finder-launched app gets a bare PATH, so commands added in ~/.zshrc would look missing.
    """
    global _SHELL_PATH
    if _SHELL_PATH is None:
        _SHELL_PATH = ""
        shell = os.environ.get("SHELL") or "/bin/zsh"
        if sys.platform != "win32" and os.path.basename(shell) in ("zsh", "bash", "fish", "sh"):
            try:
                out = subprocess.run([shell, "-ilc", "printf '\\n__TASET_PATH__%s\\n' \"$PATH\""],
                                     capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
                for line in out.stdout.splitlines():
                    if line.startswith("__TASET_PATH__"):
                        _SHELL_PATH = line[len("__TASET_PATH__"):]
            except (OSError, subprocess.SubprocessError):
                pass
    return _SHELL_PATH


def app_copies(home=None):
    """Folders holding a copy of an agent's command line that an app keeps for itself, newest first.

    Someone who uses Claude Code only inside the Claude desktop app has no `claude` on any PATH: the app keeps
    its own copy under Application Support. An older installer put one in ~/.claude/local.
    """
    home = Path(home or Path.home())
    found = [p for p in (home / "Library/Application Support/Claude/claude-code").glob("*/*/claude.app/Contents/MacOS/claude")
             if os.access(p, os.X_OK)]
    found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    local = home / ".claude/local/claude"
    if os.access(local, os.X_OK):
        found.append(local)
    return [p.parent for p in found]


def cli_environment():
    """The user's usual CLI locations, which a Finder-launched app does not inherit."""
    home = Path.home()
    extra = [home / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin"), home / ".bun/bin",
             home / ".cargo/bin", home / ".npm-global/bin", home / ".volta/bin", home / ".opencode/bin",
             home / "Library/pnpm", Path("/Applications/Codex.app/Contents/Resources")]
    nvm = sorted((home / ".nvm/versions/node").glob("v*/bin"),
                 key=lambda p: p.stat().st_mtime, reverse=True)
    env = dict(os.environ)
    parts = [env.get("PATH", ""), shell_path(), *map(str, [*extra, *nvm, *app_copies()])]
    seen, ordered = set(), []
    for part in os.pathsep.join(p for p in parts if p).split(os.pathsep):
        if part and part not in seen:
            seen.add(part)
            ordered.append(part)
    env["PATH"] = os.pathsep.join(ordered)
    return env


def find_cli(client, env):
    return shutil.which(client, path=env["PATH"])


def probe(server, timeout=25):
    """Start the registered command as an agent would and list its tools. Reads nothing."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def run():
        params = StdioServerParameters(command=server[0], args=server[1:])
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            return [t.name for t in (await session.list_tools()).tools]

    began = time.monotonic()
    try:
        tools = asyncio.run(asyncio.wait_for(run(), timeout))
    except Exception as error:  # a startup failure is the result, not a crash
        return {"ok": False, "error": (str(error) or type(error).__name__)[-300:]}
    return {"ok": True, "tools": sorted(tools), "ms": round((time.monotonic() - began) * 1000)}


def _registration(client, name, server, env, cwd, run):
    lookup = [client, "mcp", "get", name]
    if client == "codex":
        lookup.append("--json")
    try:
        found = run(lookup, capture_output=True, text=True, env=env, cwd=cwd, timeout=20)
    except (OSError, subprocess.SubprocessError) as error:
        return {"state": "unknown", "detail": f"{TITLES[client]} could not be asked: {error}"}
    message = found.stdout + found.stderr
    if found.returncode == 0:
        if client == "codex":
            try:
                config = json.loads(found.stdout)
                transport = config["transport"]
            except (ValueError, KeyError):
                return {"state": "unknown", "detail": "Codex returned a configuration this app cannot read."}
            same = (config.get("enabled", True) and transport.get("type") == "stdio"
                    and transport.get("command") == server[0] and transport.get("args") == server[1:])
            return ({"state": "connected", "detail": "Registered with the exact command this app would use."} if same
                    else {"state": "different", "detail": f"{name} exists with other settings. It was not changed."})
        return {"state": "present",
                "detail": "Claude Code reports this workspace for this project folder. Claude does not print "
                          "its arguments in a checkable form, so confirm with: claude mcp get " + name}
    if any(f"No MCP server named {q}{name}{q}" in message for q in ("'", '"')):
        where = " in this project folder" if client == "claude" else ""
        return {"state": "missing", "detail": f"Not registered{where}."}
    return {"state": "unknown", "detail": (message.strip() or "no answer")[-300:]}


def inspect(client, home, workspace, cwd=None, *, run=subprocess.run, check_server=probe, store=None):
    """What would happen if an agent asked for this workspace right now. Changes nothing."""
    name, server = server_command(home, workspace)
    env = cli_environment()
    path = find_cli(client, env)
    result = {"client": client, "title": TITLES[client], "name": name,
              "cli": {"found": bool(path), "path": path or "", "version": ""},
              "command": shlex.join(server)}
    if path:
        try:
            version = run([path, "--version"], capture_output=True, text=True, env=env, timeout=15)
            result["cli"]["version"] = (version.stdout or version.stderr).strip().splitlines()[0][:80]
        except (OSError, subprocess.SubprocessError, IndexError):
            pass
        result["registration"] = _registration(client, name, server, env, cwd, run)
    else:
        result["registration"] = {"state": "cli missing", "detail": f"{TITLES[client]} is not installed for this account."}
    result["server"] = check_server(server) if check_server else {"ok": None}
    if store is not None:
        sources = store.sources()
        result["shared_sources"] = sum(1 for x in sources if x["agent"])
        result["total_sources"] = len(sources)
    from .governance import require_client

    try:
        require_client(client)
    except ValueError as blocked:
        result["policy_blocked"] = str(blocked)
    result["next_step"] = next_step(result)
    return result


def next_step(result):
    title, state = result["title"], result["registration"]["state"]
    if result.get("policy_blocked"):
        return result["policy_blocked"]
    if not result["cli"]["found"]:
        return f"Install {title}, then check again. Guide: {DOCS[result['client']]}"
    if result["server"].get("ok") is False:
        return "The memory server did not start. Restart Taset Neo; if it persists, run taset doctor."
    if state == "missing":
        return "Choose Connect this workspace" + (", using the project folder you will work in." if result["client"] == "claude" else ".")
    if state == "different":
        return f"Another {title} entry uses this name with other settings. Remove it in {title}, then connect again."
    if result.get("shared_sources") == 0:
        return "Connected, but no source is shared yet. In Sources, grant an agent access to one source."
    if state in ("connected", "present"):
        return f"Ready. Start a fresh {title} session and ask it to search Taset memory and cite the source."
    return f"Run: {result['client']} mcp get {result['name']}"
