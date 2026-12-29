"""What your coding agents did: Claude Code and Codex session logs, read into memory as cited steps.

Each agent session becomes one source (kind "session", channel "agent"). It opens with a digest
(where it ran, what you asked, what it ran and changed, how long it took, what it cost), then one
step per request, answer and tool call. Tool steps keep what was done and a short outcome, never
the full output. Credentials are removed on the way in (``Store.ingest``), and Taset's own memory
reads and the agents' UI-only tools are left out, so memory does not fill up with reads of itself.

Nothing is read until the owner turns an agent on. Only sessions changed in the last ``WINDOW_DAYS``
days before that are read, and each file is re-read only when it changed. Sessions stay private
(owner and in-app chat only) unless the owner shares agent work with connected agents.

Where the logs are:
    Claude Code  ~/.claude/projects/<project>/<session>.jsonl
    Codex        ~/.codex/sessions/YYYY/MM/DD/rollout-…-<session>.jsonl
"""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

AGENTS = {
    "claude": {"name": "Claude Code", "root": "~/.claude/projects", "pattern": "*/*.jsonl"},
    "codex": {"name": "Codex", "root": "~/.codex/sessions", "pattern": "*/*/*/*.jsonl"},
}
WINDOW_DAYS = 7
MAX_STEPS = 1500
STEP_TEXT = 1200  # your requests
ANSWER_TEXT = 600  # the agent's answers and actions
OUTCOME_TEXT = 160
SETTLE_SECONDS = 600  # a session still being written is re-read at most this often
SYNC_EVERY = 120
READER = 3  # bump when what is read from a log changes, so sessions already in memory are read again
SOURCE_PREFIX = "Agent work · "
IDENTITY_PREFIX = "agent-trace:"
# Taset's own reads (memory about memory) and tools that only drive an app's interface.
SKIP_TOOLS = ("mcp__taset", "mcp__ccd_", "mcp__visualize", "ToolSearch", "TodoWrite")
SHARE_TEXT = ("What Claude Code and Codex did will be shared with agents connected to this workspace: your "
              "requests, the commands they ran, files they changed and short outcomes. What they read is sent to "
              "that agent's provider. Every read is logged. Turn this off at any time.")
# Text an agent or its app put into the conversation, not something the person typed.
INJECTED = ("<", "# AGENTS.md", "Caveat:", "[Request interrupted", "This session is being continued")


CODEX_COMMAND = re.compile(r"exec_command\(\{[^}]*?\bcmd\s*:\s*(`|\"|')((?:\\.|(?!\1).)*)\1", re.S)
CODEX_FILE = re.compile(r"\*\*\* (?:Update|Add|Delete) File: ([^\n\\`]+)")
CODEX_TOOL = re.compile(r"tools\.(mcp__[\w-]+|[a-z_]+)\(")


def codex_script(raw):
    """What one of Codex's code-mode calls did: the shell commands inside it, files patched, or the tool it
    used. Calls that only check on a running command return None."""
    commands = [m.group(2).replace("\\n", "\n").replace("\\'", "'") for m in CODEX_COMMAND.finditer(raw)]
    if commands:
        lines = [line.strip() for c in commands for line in c.splitlines() if line.strip()]
        return "ran: " + _clip("; ".join(lines), 400)
    patched = CODEX_FILE.findall(raw)
    if patched:
        return "changed " + ", ".join(dict.fromkeys(x.strip() for x in patched[:6]))
    used = [t for t in CODEX_TOOL.findall(raw) if t not in ("write_stdin", "wait", "exec_command")]
    if used:
        return "used " + ", ".join(dict.fromkeys(used[:3]))
    if "write_stdin" in raw or "wait(" in raw:
        return None
    return "ran: " + _clip(raw, 400)


def injected(text):
    return str(text).lstrip().startswith(INJECTED)


# ---------------------------------------------------------------- settings

def settings(store):
    try:
        on = json.loads(store.setting("agent_traces", "{}") or "{}")
    except ValueError:
        on = {}
    return {"agents": {k: bool(on.get(k)) for k in AGENTS},
            "share": store.setting("agent_traces_share", "off") == "on",
            "since": float(store.setting("agent_traces_since", "0") or 0),
            "found": {k: found(k) for k in AGENTS}}


def configure(store, agent, on):
    if agent not in AGENTS:
        raise ValueError(f"choose one of: {', '.join(AGENTS)}")
    current = settings(store)
    agents = {**current["agents"], agent: bool(on)}
    with store.tx():
        store.setting_set("agent_traces", json.dumps(agents, sort_keys=True))
        if on and not current["since"]:
            store.setting_set("agent_traces_since", str(time.time() - WINDOW_DAYS * 86400))
    return settings(store)


def share(store, on, consent=None):
    if on and consent != SHARE_TEXT:
        raise ValueError("sharing agent work needs agreement to the text exactly as shown")
    with store.tx():
        store.setting_set("agent_traces_share", "on" if on else "off")
        _seen_table(store)
        store.db.execute("DELETE FROM trace_seen")  # read every session again with the new audience
    return settings(store)


def root(agent, home=None):
    base = AGENTS[agent]["root"]
    return Path(base.replace("~", str(home), 1)) if home else Path(base).expanduser()


def found(agent, home=None):
    return root(agent, home).is_dir()


def files(agent, since=0.0, home=None):
    """Session logs of one agent changed after ``since``, oldest first. Taset's own chats are skipped
    (they are already in memory as chats)."""
    base = root(agent, home)
    if not base.is_dir():
        return []
    out = []
    for path in base.glob(AGENTS[agent]["pattern"]):
        if "taset-neo-agent-sessions" in path.parent.name or not path.is_file() or path.is_symlink():
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime >= since:
            out.append((mtime, path))
    return [p for _, p in sorted(out)]


# ---------------------------------------------------------------- reading one session

def _clip(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _iso(value):
    """A log timestamp as ISO 8601 UTC, or None."""
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            moment = datetime.fromtimestamp(value / 1000 if value > 1e11 else value, timezone.utc)
        else:
            moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if moment.tzinfo is None:
                return None
        return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (ValueError, OverflowError, OSError):
        return None


def describe_tool(name, args):
    """One line saying what a tool call did, in plain words."""
    args = args if isinstance(args, dict) else {}
    if name in ("Bash", "exec", "shell", "local_shell", "exec_command"):
        command = args.get("command") or args.get("cmd") or args.get("input") or ""
        if isinstance(command, list):
            command = " ".join(map(str, command))
        return f"ran: {_clip(command, 400)}"
    if name in ("Edit", "MultiEdit", "NotebookEdit"):
        return f"edited {args.get('file_path') or args.get('notebook_path') or 'a file'}"
    if name == "Write":
        return f"wrote {args.get('file_path', 'a file')}"
    if name == "apply_patch":
        files_ = [line.split(":", 1)[1].strip() for line in str(args.get("input", "")).splitlines()
                  if line.startswith(("*** Update File:", "*** Add File:", "*** Delete File:"))]
        return "changed " + (", ".join(files_[:6]) if files_ else "files")
    if name == "Read":
        return f"read {args.get('file_path', 'a file')}"
    if name in ("Grep", "Glob"):
        return f"searched files for {_clip(args.get('pattern', ''), 120)}"
    if name == "WebSearch":
        return f"searched the web for {_clip(args.get('query', ''), 160)}"
    if name == "WebFetch":
        return f"opened {_clip(args.get('url', ''), 200)}"
    if name in ("Agent", "Task"):
        return f"asked a helper agent: {_clip(args.get('description') or args.get('prompt', ''), 200)}"
    detail = ", ".join(f"{k}={_clip(v, 60)}" for k, v in list(args.items())[:3])
    return f"used {name}" + (f" ({detail})" if detail else "")


def _outcome(content, is_error=False):
    if isinstance(content, list):
        content = " ".join(x.get("text", "") for x in content if isinstance(x, dict) and x.get("type") in
                           ("text", "output_text", "input_text"))
    text = _clip(content, OUTCOME_TEXT)
    if is_error:
        return "failed: " + (text or "error")
    return text


def _skip(name):
    return any(str(name).startswith(prefix) for prefix in SKIP_TOOLS)


def _inside_taset(cwd, taset_home=None):
    """A chat started inside Taset (its folder is under Taset's home): already in memory as a chat, and it
    may have read private memory."""
    cwd = str(cwd or "")
    if "/.taset-neo/" in cwd.replace("\\", "/"):  # Windows paths too
        return True
    return bool(taset_home) and bool(cwd) and Path(cwd).is_relative_to(Path(taset_home))


def read_claude(path, taset_home=None):
    """Steps of one Claude Code session file."""
    meta = {"agent": "Claude Code", "session": Path(path).stem, "project": None, "branch": None, "title": None,
            "cost": None, "seconds": None, "lines_added": None, "lines_removed": None}
    steps, pending = [], {}
    own = Path(path).stem  # a resumed or forked session's file starts with a copy of the earlier session
    earlier = {"cost": 0.0, "busy": 0.0}
    with open(path, encoding="utf-8", errors="replace") as log:
        for line in log:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            kind = o.get("type")
            if kind == "ai-title":
                meta["title"] = o.get("aiTitle") or meta["title"]
                continue
            if kind == "cost-state":
                # totalDuration is wall-clock time since the process started (idle hours included, and it
                # keeps growing across resumes). The agent's own working time is model time plus tool time.
                busy = (o.get("totalAPIDuration") or 0) + (o.get("totalToolDuration") or 0)
                cost = o.get("totalCostUSD") or 0
                if o.get("sessionId") not in (None, own):  # the earlier session's running total, copied in
                    earlier = {"cost": max(earlier["cost"], cost), "busy": max(earlier["busy"], busy)}
                    continue
                # Totals are running totals for the whole conversation: this session's share is what was added.
                meta["cost"] = round(max(0.0, cost - earlier["cost"]), 4) or None
                meta["seconds"] = max(0.0, busy - earlier["busy"]) / 1000 or None
                meta["lines_added"], meta["lines_removed"] = o.get("totalLinesAdded"), o.get("totalLinesRemoved")
                continue
            if kind not in ("user", "assistant") or o.get("isSidechain"):
                continue
            if _inside_taset(o.get("cwd"), taset_home):
                return meta, []  # a chat inside Taset: already in memory as a chat
            meta["session"] = o.get("sessionId") or meta["session"]
            meta["project"] = meta["project"] or o.get("cwd")
            meta["branch"] = meta["branch"] or o.get("gitBranch")
            at = _iso(o.get("timestamp"))
            content = (o.get("message") or {}).get("content")
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
            for part in content or []:
                if not isinstance(part, dict):
                    continue
                t = part.get("type")
                if kind == "user" and t == "text":
                    text = part.get("text", "")
                    if injected(text):
                        continue
                    if text.strip():
                        steps.append({"role": "user", "at": at, "text": text})
                elif kind == "assistant" and t == "text" and part.get("text", "").strip():
                    steps.append({"role": "assistant", "at": at, "text": part["text"]})
                elif kind == "assistant" and t == "tool_use" and not _skip(part.get("name")):
                    step = {"role": "tool", "at": at, "tool": part.get("name"),
                            "text": describe_tool(part.get("name"), part.get("input"))}
                    pending[part.get("id")] = step
                    steps.append(step)
                elif kind == "user" and t == "tool_result" and part.get("tool_use_id") in pending:
                    step = pending.pop(part["tool_use_id"])
                    step["outcome"] = _outcome(part.get("content"), part.get("is_error"))
                    step["ok"] = not part.get("is_error")
    return meta, steps


def read_codex(path, taset_home=None):
    """Steps of one Codex rollout file."""
    meta = {"agent": "Codex", "session": Path(path).stem, "project": None, "branch": None, "title": None,
            "cost": None, "seconds": None, "lines_added": None, "lines_removed": None}
    steps, pending, seconds = [], {}, 0.0
    with open(path, encoding="utf-8", errors="replace") as log:
        for line in log:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            kind, p = o.get("type"), o.get("payload") or {}
            at = _iso(o.get("timestamp"))
            if kind == "session_meta" and isinstance(p, dict):
                meta["session"] = p.get("id") or p.get("session_id") or meta["session"]
                meta["project"] = p.get("cwd")
                continue
            if kind == "turn_context" and isinstance(p, dict):
                meta["project"] = meta["project"] or p.get("cwd")
                continue
            if kind == "event_msg" and isinstance(p, dict) and p.get("type") == "task_complete":
                seconds += (p.get("duration_ms") or 0) / 1000
                continue
            if kind != "response_item" or not isinstance(p, dict):
                continue
            t = p.get("type")
            if t == "message" and p.get("role") in ("user", "assistant"):
                text = "\n".join(x.get("text", "") for x in p.get("content") or [] if isinstance(x, dict)
                                 and x.get("type") in ("input_text", "output_text", "text"))
                if text.strip() and not injected(text):
                    steps.append({"role": p["role"], "at": at, "text": text})
            elif t in ("custom_tool_call", "function_call") and not _skip(p.get("name")):
                raw = p.get("input") if t == "custom_tool_call" else p.get("arguments")
                if p.get("name") in ("wait", "write_stdin"):
                    continue  # checking on a running command, not a new action
                if p.get("name") == "exec" and isinstance(raw, str):
                    what = codex_script(raw)
                    if not what:
                        continue
                    step = {"role": "tool", "at": at, "tool": "exec", "text": what}
                    pending[p.get("call_id")] = step
                    steps.append(step)
                    continue
                try:
                    args = json.loads(raw) if isinstance(raw, str) and raw.lstrip().startswith("{") else {"input": raw}
                except ValueError:
                    args = {"input": raw}
                step = {"role": "tool", "at": at, "tool": p.get("name"), "text": describe_tool(p.get("name"), args)}
                pending[p.get("call_id")] = step
                steps.append(step)
            elif t in ("custom_tool_call_output", "function_call_output") and p.get("call_id") in pending:
                step = pending.pop(p["call_id"])
                out = p.get("output")
                if isinstance(out, str) and out.lstrip().startswith("{"):
                    try:
                        out = json.loads(out).get("output", out)
                    except (ValueError, AttributeError):
                        pass
                step["outcome"] = _outcome(out)
    meta["seconds"] = seconds or None
    if _inside_taset(meta["project"], taset_home):
        return meta, []  # a chat inside Taset (it may have read private memory): already in memory as a chat
    return meta, steps


def changed_files(steps):
    """Every file the session changed, in order, as paths."""
    out = []
    for s in steps:
        if s["role"] == "tool" and s["text"].startswith(("edited ", "wrote ", "changed ")):
            for name in s["text"].split(" ", 1)[1].split(", "):
                if name and name not in out and name != "files":
                    out.append(name)
    return out


def digest(meta, steps):
    """The session in two sentences: where, what was asked, what was done."""
    project = Path(meta["project"]).name if meta.get("project") else "an unknown folder"
    asks = [s for s in steps if s["role"] == "user"]
    tools = [s for s in steps if s["role"] == "tool"]
    ran = sum(1 for s in tools if s["text"].startswith("ran:"))
    changed = []
    for s in tools:
        if s["text"].startswith(("edited ", "wrote ", "changed ")):
            for name in s["text"].split(" ", 1)[1].split(", "):
                name = Path(name).name
                if name and name not in changed:
                    changed.append(name)
    failed = sum(1 for s in tools if s.get("ok") is False)
    parts = [f"{meta['agent']} session in {project}" + (f" on branch {meta['branch']}" if meta.get("branch") else "")
             + (f": {meta['title']}" if meta.get("title") else "") + "."]
    if asks:
        parts.append(f"You asked {len(asks)} time{'s' if len(asks) != 1 else ''}, first: “{_clip(asks[0]['text'], 200)}”.")
    did = []
    if ran:
        did.append(f"ran {ran} command{'s' if ran != 1 else ''}")
    if changed:
        did.append("changed " + ", ".join(changed[:8]) + (f" and {len(changed) - 8} more" if len(changed) > 8 else ""))
    if failed:
        did.append(f"{failed} step{'s' if failed != 1 else ''} failed")
    if did:
        parts.append("It " + "; ".join(did) + ".")
    if meta.get("seconds"):
        parts.append(f"Working time about {max(1, round(meta['seconds'] / 60))} min.")
    if meta.get("cost"):
        parts.append(f"Cost ${meta['cost']:.2f}.")
    return " ".join(parts)


def spans(meta, steps):
    """Store spans: the digest, then one per step. User requests keep the shape the pattern finder reads."""
    steps = steps[:MAX_STEPS]
    first = next((s["at"] for s in steps if s.get("at")), None)
    base = {"session_id": meta["session"], "application": meta["agent"], "channel": "agent",
            "project": meta.get("project") or ""}
    project = Path(meta["project"]).name if meta.get("project") else "?"
    out = [{**base, "text": digest(meta, steps), "role": "summary", "offset": 0,
            **({"recorded_at": first} if first else {}), "locator": f"{meta['agent']} · {project} · summary"}]
    files_ = changed_files(steps)
    if len(files_) > 8:
        out.append({**out[0], "role": "files", "text": f"All {len(files_)} files changed in this session: "
                    + ", ".join(files_[:200]), "locator": f"{meta['agent']} · {project} · files changed"})
    for s in steps:
        text = _clip(s["text"], STEP_TEXT if s["role"] == "user" else ANSWER_TEXT)
        if s["role"] == "tool":
            text = f"{meta['agent']} {text}" + (f" → {s['outcome']}" if s.get("outcome") else "")
        else:
            text = f"{s['role']}: {text}"
        span = {**base, "text": text, "role": s["role"], "offset": 0,
                "locator": f"{s.get('at') or ''} · {meta['agent']} · {project}"}
        if s.get("at"):
            span["recorded_at"] = s["at"]
        if s.get("tool"):
            span["tool"] = s["tool"]
        out.append(span)
    return out


ACTIONS = ("ran:", "edited ", "wrote ", "changed ", "asked a helper", "searched the web", "opened ")


def condense(steps):
    """Keep what matters later: every request, the agent's final answer to each, and the actions it took
    (commands, file changes, web lookups, helpers) plus anything that failed. File reads, interface
    clicks and the agent's in-between remarks are dropped."""
    out = []
    for i, s in enumerate(steps):
        if s["role"] == "user":
            out.append(s)
        elif s["role"] == "assistant":
            nxt = next((x["role"] for x in steps[i + 1:] if x["role"] in ("user", "assistant")), None)
            if nxt != "assistant":  # the last thing it said before you spoke again
                out.append(s)
        elif s["text"].startswith(ACTIONS) or s.get("ok") is False:
            out.append(s)
    return out


def read(agent, path, taset_home=None):
    meta, steps = (read_claude if agent == "claude" else read_codex)(path, taset_home)
    return meta, condense(steps)


# ---------------------------------------------------------------- sync

def _seen_table(store):
    store.db.execute("CREATE TABLE IF NOT EXISTS trace_seen(ident TEXT PRIMARY KEY, stamp TEXT, at REAL)")


def sync(store, now=None, home=None, force=False):
    """Read new or changed sessions of the agents the owner turned on. Returns counts."""
    now = time.time() if now is None else now
    cfg = settings(store)
    report = {"read": 0, "unchanged": 0, "skipped": 0, "failed": 0}
    if not any(cfg["agents"].values()):
        return report
    with store.tx():
        _seen_table(store)
    for agent, on in cfg["agents"].items():
        if not on:
            continue
        for path in files(agent, cfg["since"], home):
            try:
                st = path.stat()
            except OSError:
                continue
            stamp = f"r{READER}:{st.st_size}:{st.st_mtime_ns}"
            ident = store.tag("trace", str(path).encode())
            row = store.db.execute("SELECT stamp, at FROM trace_seen WHERE ident=?", (ident,)).fetchone()
            if row and row["stamp"] == stamp:
                report["unchanged"] += 1
                continue
            if row and not force and now - st.st_mtime < SETTLE_SECONDS and now - (row["at"] or 0) < SETTLE_SECONDS:
                report["skipped"] += 1  # still being written; take it again a little later
                continue
            try:
                meta, steps = read(agent, path, Path(store.directory).parent)
                if steps:
                    project = Path(meta["project"]).name if meta.get("project") else "session"
                    name = SOURCE_PREFIX + f"{meta['agent']} · {project}" + (f" · {meta['title']}" if meta.get("title") else "")
                    store.ingest(name[:200], spans(meta, steps), IDENTITY_PREFIX + f"{agent}:{meta['session']}",
                                 cfg["share"], "session")
                    report["read"] += 1
            except ValueError as exc:  # deleted by the owner, paused imports, nothing readable
                report["failed" if "paused" in str(exc) else "skipped"] += 1
                if "paused" in str(exc):
                    return report
            except OSError:
                report["failed"] += 1
                continue
            with store.tx():
                store.db.execute("INSERT INTO trace_seen VALUES(?,?,?) ON CONFLICT(ident) DO UPDATE SET "
                                 "stamp=excluded.stamp, at=excluded.at", (ident, stamp, now))
    return report


def status(store):
    cfg = settings(store)
    sessions = sum(1 for s in store.sources() if str(s.get("name", "")).startswith(SOURCE_PREFIX))
    return {**cfg, "sessions": sessions}


class Syncer:
    """Reads agent sessions in the background while the app runs, on its own store connection."""

    def __init__(self, home, workspace, every=SYNC_EVERY):
        self.home, self.workspace, self.every = home, workspace, every
        self._stop = threading.Event()
        self.thread = None
        self.last = None

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self._stop.clear()
        self.thread = threading.Thread(target=self._loop, name="taset-agent-traces", daemon=True)
        self.thread.start()

    def nudge(self):
        self._stop.set()
        if self.thread:
            self.thread.join(1)
        self.start()

    def stop(self, wait=3):
        self._stop.set()
        if self.thread:
            self.thread.join(wait)

    def _loop(self):
        from .store import Store
        store = None
        try:
            store = Store(self.home, self.workspace)
            while not self._stop.is_set():
                try:
                    self.last = {**sync(store), "at": time.time()}
                except Exception as exc:  # keep the app running; the next round tries again
                    self.last = {"error": str(exc)[:200], "at": time.time()}
                self._stop.wait(self.every)
        finally:
            if store is not None:
                store.db.close()



# ---------------------------------------------------------------- command line

def register(sub):
    cmd = sub.add_parser("agent-work", help="remember what Claude Code and Codex did (their session logs)")
    ops = cmd.add_subparsers(dest="operation", required=True)
    ops.add_parser("status", help="which agents are read, and how many sessions are in memory")
    for name in ("on", "off"):
        op = ops.add_parser(name, help=f"turn reading one agent's sessions {name}")
        op.add_argument("agent", choices=sorted(AGENTS))
    ops.add_parser("sync", help="read new and changed sessions now")
    sh = ops.add_parser("share", help="share agent work with connected agents (asks you to agree)")
    sh.add_argument("state", choices=["on", "off"])


def dispatch(store, args, ask=input):
    import sys
    if args.operation == "status":
        return status(store)
    if args.operation in ("on", "off"):
        result = configure(store, args.agent, args.operation == "on")
        if args.operation == "on":
            result["read"] = sync(store, force=True)
        return result
    if args.operation == "sync":
        return sync(store, force=True)
    if args.operation == "share":
        if args.state == "off":
            return share(store, False)
        print(SHARE_TEXT, file=sys.stderr)
        if not sys.stdin.isatty() or ask("Type 'share' to agree: ").strip() != "share":
            raise ValueError("not shared: agreement needs an interactive terminal and the word 'share'")
        return share(store, True, consent=SHARE_TEXT)
