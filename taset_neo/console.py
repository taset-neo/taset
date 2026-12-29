"""Taset in a terminal: `taset` with nothing after it.

The first run explains what is recorded, asks whether to record at all, walks through the one macOS
permission and offers to connect an agent. After that the window is the recorder: it records while it is
open, answers questions typed into it, and takes a few commands that start with a slash. `taset record`
is the same recorder with no prompt, and `taset reset` erases everything in one command.

Plain lines of text only (no full-screen drawing), so it works in every terminal and over ssh.
"""

from __future__ import annotations

import os
import shutil
import signal
import sys
import textwrap
import threading
import time
from datetime import datetime
from pathlib import Path

from . import __version__, activity, recorder

SETUP_DONE = "terminal_setup"
TITLE = activity.OWN_WINDOW  # the recorder skips a window with this title: memory never records itself

WELCOME = """\
Taset remembers your workday, on this Mac.

What it does
  While it runs, it reads the words in the window you have in front, every few seconds, and keeps
  them encrypted in {home}. Later you can ask "what did the client say about pricing?", here or
  through Claude Code or Codex, and get the answer with where it came from.

What it never does
  It keeps no video and no screenshots. It never reads keystrokes, the clipboard or password
  fields. Password managers and sign-in and payment pages are skipped. Nothing leaves this Mac
  unless you share it with an agent, and you can erase everything with: taset reset"""

HELP = """\
Type a question to search your memory, or one of these:

  /status              what is happening now
  /record on | off     turn recording on or off
  /pause [minutes]     stop reading for a while      /resume   carry on
  /today               what was recorded today
  /note <text>         save a note
  /ask [agent] <q>     let Claude Code or Codex answer from your memory
  /connect [agent]     connect Claude Code or Codex to this memory
  /share on | off      whether agents can read new recordings
  /apps                apps open now (names to use with /exclude)
  /exclude [app|site <name>]    never record an app or a site     /include app|site <name>   undo
  /permissions         check the macOS permission again
  /setup               run the first-run questions again
  /reset               erase everything Taset remembers on this Mac
  /quit                stop recording and leave (Ctrl+C does the same)"""

KEEP_OPEN = ("Keep this window open: Taset records only while it runs here. "
             "Closing the window or pressing Ctrl+C stops it. Next time, just run: taset")


class Screen:
    """Where lines go and answers come from. Tests pass their own ``ask`` and ``out``."""

    def __init__(self, ask=None, out=None, tty=None, width=None):
        self.out = out or sys.stdout
        try:  # a terminal that is not UTF-8 shows ? for ● and ✓ instead of crashing
            self.out.reconfigure(errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
        self._ask = ask or input
        self.tty = (self.out.isatty() and sys.stdin.isatty()) if tty is None else tty
        self.color = self.tty and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"
        self.width = width or min(96, shutil.get_terminal_size((88, 24)).columns)
        self.lock = threading.Lock()

    def paint(self, text, code):
        return f"\033[{code}m{text}\033[0m" if self.color else text

    def bold(self, text):
        return self.paint(text, "1")

    def dim(self, text):
        return self.paint(text, "2")

    def good(self, text):
        return self.paint(text, "32")

    def warn(self, text):
        return self.paint(text, "33")

    def bad(self, text):
        return self.paint(text, "31")

    def say(self, text=""):
        with self.lock:
            print(text, file=self.out, flush=True)

    def wrap(self, text, indent="  ", hang=""):
        for block in str(text).split("\n"):
            self.say(textwrap.fill(block, self.width, initial_indent=indent, subsequent_indent=indent + hang)
                     if block else "")

    def ask(self, prompt):
        return self._ask(prompt).strip()

    def yes(self, question, default=False):
        """A yes/no question. Enter takes the default; anything unclear counts as no."""
        answer = self.ask(f"{question} [{'Y/n' if default else 'y/N'}] ").casefold()
        if not answer:
            return default
        return answer in ("y", "yes")

    def title(self, text):
        if self.tty:
            with self.lock:
                self.out.write(f"\033]0;{text}\007")
                self.out.flush()


# ---------------------------------------------------------------- small helpers

def clock(value):
    """A stored moment (seconds or ISO text) as a local time of day."""
    if not value:
        return ""
    if isinstance(value, str):
        from .chronology import instant
        try:
            value = instant(value)
        except ValueError:
            return value[11:16]
    return datetime.fromtimestamp(value).strftime("%H:%M")


def holder():
    from . import mac_permissions
    return mac_permissions.holder_name()


def describe(ui, cfg, status, elsewhere=False, prompt=True):
    """One line saying what the recorder is doing (``prompt``: slash commands can be typed here)."""
    if elsewhere:
        return ui.dim("◌ Another Taset on this Mac is already recording. This window only asks and changes settings.")
    if not cfg["allowed"]:
        return ui.dim("○ Recording is off by your organization's policy.")
    if not cfg["on"]:
        return ui.dim("○ Recording is off.") + ("  Turn it on with /record on" if prompt else "")
    state = (status or {}).get("state", "starting")
    saved = (status or {}).get("saved", 0)
    count = f"{saved} saved since this window opened"
    if state == "recording":
        last = status.get("last_app")
        tail = f" · last: {activity.app_label(last)} at {clock(status.get('last_at'))}" if last else ""
        return ui.good("● Recording") + f" · {count}{tail}"
    if state == "paused":
        until = status.get("paused_until")
        return ui.warn("‖ Paused") + (f" until {clock(until)}" if until else "") + ("  Carry on with /resume" if prompt else "")
    if state == recorder.NO_PERMISSION:
        return ui.bad(f"! Not recording: macOS has not allowed {holder()} to read the screen.") + ("  Fix it with /permissions" if prompt else "  For the steps, run taset and type /permissions")
    if state == recorder.ELSEWHERE:
        return ui.dim("◌ Another Taset on this Mac is recording; this one waits.")
    if state == "error":
        return ui.bad("! Recording stopped by an error: ") + str(status.get("error") or "")[:200]
    if state == "imports paused":
        return ui.warn("‖ Waiting: capture is paused for this workspace.")
    return ui.dim("… Starting")


def window_title(cfg, status, elsewhere=False):
    state = (status or {}).get("state")
    if elsewhere or not cfg["on"]:
        word = "not recording"
    else:
        word = {"recording": "recording", "paused": "paused", recorder.NO_PERMISSION: "needs permission",
                "error": "stopped"}.get(state, "starting")
    return f"{TITLE} {word}"


# ---------------------------------------------------------------- permission

def permission_step(ui, check=None, request=None, open_pane=None, wait=time.sleep, patience=300):
    """Walk the person through the one macOS switch. Returns whether reading the screen is allowed.

    Nothing here changes a setting: it opens the right page and waits while the person flips the switch.
    """
    from . import mac_permissions

    check = check or recorder.screen_permitted
    if check():
        ui.say("  " + ui.good("✓") + f" macOS already lets {holder()} read the screen.")
        return True
    name, pane = holder(), mac_permissions.pane_name("accessibility")
    ui.say()
    ui.wrap(f"macOS decides which programs may read what is on the screen. Taset runs inside {name}, "
            f"so the permission is given to {name}.")
    ui.say()
    ui.wrap(f"1. Press Enter. System Settings opens at Privacy & Security, {pane}.\n"
            f"2. Turn on the switch next to {name}. If {name} is not in the list, press + and add it.\n"
            f"3. Come back here. This window notices by itself.", "    ", "   ")
    ui.say()
    ui.wrap(f"Good to know: the switch covers every program you run from {name}, not only Taset. "
            f"You can turn it off again in the same place at any time.")
    try:
        ui.ask("  Press Enter to open System Settings (Ctrl+C to do this later) ")
    except (KeyboardInterrupt, EOFError):
        ui.say()
        ui.wrap("Skipped. Recording starts by itself as soon as the switch is on. /permissions shows these steps again.")
        return False
    try:
        (request or mac_permissions.request_accessibility)()
        (open_pane or _open_pane)(mac_permissions.PANES["accessibility"])
    except Exception:  # the page can still be opened by hand
        pass
    ui.say(ui.dim("  Waiting for the switch… (Ctrl+C to stop waiting)"))
    waited = 0
    try:
        while waited < patience:
            if check():
                ui.say("  " + ui.good("✓") + " Allowed. Recording can start.")
                return True
            wait(2)
            waited += 2
    except KeyboardInterrupt:
        ui.say()
    ui.wrap(f"Not allowed yet. Recording starts by itself once the switch is on. If it is on and nothing "
            f"happens, quit {name}, open it again and run: taset")
    return False


def _open_pane(address):
    import subprocess
    if sys.platform == "darwin":
        subprocess.run(["/usr/bin/open", address], capture_output=True, timeout=10)


# ---------------------------------------------------------------- first run

def reader_ready(ui, prepare=None):
    """A Terminal install compiles the screen reader once. False (with the reason shown) when it cannot."""
    if sys.platform != "darwin":
        return True
    if prepare is None:
        from .mac_helpers import prepare
    ui.say(ui.dim("  Preparing the screen reader (once, a few seconds)…"))
    result = prepare()
    if not result["ready"]:
        ui.wrap(ui.bad("Recording cannot start yet. ") + str(result["error"]))
        ui.wrap("After that, turn recording on with /record on")
        return False
    return True


def turn_on(ui, store, prepare=None, **permission):
    """Show the exact scope, ask, switch recording on, then the permission. Returns whether it is on."""
    cfg = recorder.settings(store)
    if not cfg["allowed"]:
        ui.wrap("Your organization's policy does not allow recording on this device.")
        return False
    scope = recorder.scope_text(store)
    ui.wrap(scope)
    ui.say()
    if not ui.yes("  Turn recording on?"):
        ui.wrap("Recording stays off. Notes, imports and questions still work. Turn it on any time with /record on")
        return False
    if not reader_ready(ui, prepare):
        return False
    recorder.configure(store, on=True, consent=scope)
    ui.say("  " + ui.good("✓") + " Recording is on.")
    permission_step(ui, **permission)
    return True


def agents_step(ui, store, home, workspace, find=None, register=None):
    """Offer to connect the agents found on this Mac and to share recordings with them."""
    from . import connect

    find = find or (lambda client: connect.find_cli(client, connect.cli_environment()))
    found = [c for c in ("claude", "codex") if find(c)]
    if not found:
        ui.wrap("No Claude Code or Codex was found on this Mac. That is fine: you can ask questions right here. "
                "After installing one, connect it with /connect")
        return []
    connected = []
    for client in found:
        title = connect.TITLES[client]
        if ui.yes(f"  Connect {title}?", default=True):
            if connect_agent(ui, home, workspace, client, register):
                connected.append(client)
    if connected:
        share_step(ui, store)
    return connected


def connect_agent(ui, home, workspace, client, register=None):
    from . import connect

    try:
        result = (register or connect.register)(client, home, workspace, cwd=os.getcwd())
    except ValueError as error:
        ui.wrap(ui.bad("Could not connect: ") + str(error))
        return False
    ui.say("  " + ui.good("✓") + f" {connect.TITLES[client]}: {result['status']}.")
    if client == "claude":
        ui.wrap("It works in every folder you open Claude Code in. Start a new Claude Code session to see it.", "    ")
    return True


def share_step(ui, store):
    cfg = recorder.settings(store)
    if cfg["share"]:
        ui.say("  New recordings are already shared with agents.")
        return True
    if not cfg["share_allowed"]:
        ui.wrap("Your organization's policy keeps recordings private, so agents see only what you share by hand.")
        return False
    ui.say()
    ui.wrap("A connected agent sees nothing until you share it. " + recorder.SHARE_TEXT)
    ui.say()
    if not ui.yes("  Share new recordings with agents?"):
        ui.wrap("Recordings stay private. Agents will find nothing in them until you choose /share on")
        return False
    recorder.share(store, True, consent=recorder.SHARE_TEXT)
    ui.say("  " + ui.good("✓") + " New recordings are shared with agents.")
    private = recorder.recordings(store, shared=False)
    if private and ui.yes(f"  Also share the {len(private)} recordings made so far?"):
        ui.say(f"  Shared {recorder.share_past(store)}.")
    return True


def setup(ui, store, home, workspace, prepare=None, find=None, register=None, **permission):
    """The first-run questions. Safe to run again: it only asks, and skips what is already decided."""
    ui.say(ui.bold(f"Taset Neo {__version__}"))
    ui.say()
    ui.say(WELCOME.format(home=_short(home)))
    ui.say()
    ui.say(ui.bold("1 of 2  Record this Mac?"))
    if recorder.settings(store)["on"]:
        ui.say("  Recording is already on.")
        permission_step(ui, **permission)
    else:
        turn_on(ui, store, prepare, **permission)
    ui.say()
    ui.say(ui.bold("2 of 2  Agents"))
    agents_step(ui, store, home, workspace, find, register)
    with store.tx():
        store.setting_set(SETUP_DONE, datetime.now().astimezone().isoformat(timespec="seconds"))
    ui.say()
    if recorder.settings(store)["on"]:
        ui.wrap(ui.bold(KEEP_OPEN))
        ui.say()


def _short(path):
    path, home = str(Path(path).expanduser()), str(Path.home())
    return "~" + path[len(home):] if path.startswith(home) else path


# ---------------------------------------------------------------- questions and commands

def answer(ui, store, question, limit=5):
    """Search everything (private included: this is the owner's own terminal) and show where each line is from."""
    from .agentkit import brief

    packet = brief(store, [question], limit, owner=True, fmt="json")
    items = packet["items"]
    if not items:
        total = len(store.sources())
        ui.wrap("Nothing in memory matches that." + ("" if total else " Nothing has been recorded yet.")
                + " Try other words, or /today to see what was recorded.")
        return 0
    for item in items:
        when = ""
        if isinstance(item.get("captured_at"), str):
            from .chronology import instant
            try:
                when = datetime.fromtimestamp(instant(item["captured_at"])).strftime("%a %d %b %H:%M")
            except ValueError:
                when = item["captured_at"][:16]
        where = [when, activity.app_label(item["application"]) if item.get("application") else item.get("source", ""),
                 str(item.get("window_title") or "")[:70]]
        ui.say()
        ui.say("  " + ui.bold(" · ".join(x for x in where if x)))
        text = " ".join(str(item["text"]).split())
        ui.wrap(text[:420] + ("…" if len(text) > 420 else ""), "    ")
        ui.say(ui.dim(f"    [{item['citation']}]"))
    ui.say()
    ui.say(ui.dim("  Read one in full: taset evidence <citation>   Let an agent answer: /ask <question>"))
    return len(items)


def show_today(ui, store):
    from . import today

    data = today.summary(store)
    if not data["readings"]:
        ui.wrap("Nothing has been recorded today.")
        return
    ui.say(f"  Today: {data['readings']} readings, {clock(data['first'])} to {clock(data['last'])}")
    for app in data["apps"]:
        ui.say(f"    {today.duration(app['seconds']):>12}  {app['app']}")
    if data["sites"]:
        ui.wrap("Sites: " + ", ".join(s["site"] for s in data["sites"]))
    for section in data["recap"]:
        ui.say("  " + ui.bold(section["title"]))
        for item in section["items"]:
            ui.wrap("- " + str(item.get("text") if isinstance(item, dict) else item)[:200], "    ")


def show_exclusions(ui, store):
    cfg = recorder.settings(store)
    ui.wrap("Apps never recorded: " + (", ".join(cfg["apps"]) or "none"))
    ui.wrap("Sites never recorded: " + (", ".join(cfg["sites"]) or "none"))
    ui.wrap("Add one with /exclude app <name> or /exclude site <address>. /apps lists the apps open now.")


def change_exclusion(ui, store, words, add):
    if len(words) < 2 or words[0] not in ("app", "site"):
        raise ValueError("say what to change, for example: /exclude site mybank.com")
    kind, name = words[0], " ".join(words[1:]).strip()
    cfg = recorder.settings(store)
    own = list(cfg["own_apps"] if kind == "app" else cfg["own_sites"])
    key = name.casefold()
    if add:
        own.append(name)
    else:
        kept = [x for x in own if x.casefold() != key]
        if len(kept) == len(own):
            policy = cfg["policy_apps"] if kind == "app" else cfg["policy_sites"]
            raise ValueError(f"{name} is set by your organization and stays excluded" if key in map(str.casefold, policy)
                             else f"{name} is not in the list")
        own = kept
    recorder.configure(store, **({"apps": own} if kind == "app" else {"sites": own}))
    ui.say(f"  {name} is {'now excluded' if add else 'recorded again'}.")


class Session:
    """One open terminal window: a recorder in the background and a prompt in front."""

    def __init__(self, ui, home, workspace, store, platform=None, permitted=None, make_recorder=None,
                 prepare=None, find=None, register=None, permission=None):
        self.ui, self.home, self.workspace, self.store = ui, home, workspace, store
        self.platform, self.permitted = platform, permitted
        self.make_recorder = make_recorder or (lambda: recorder.Recorder(home, workspace, platform=platform,
                                                                         permitted=permitted))
        self.prepare, self.find, self.register = prepare, find, register
        self.permission = permission or {}
        self.rec = None
        self.elsewhere = False
        self.erased = False
        self._seen = None
        self._watching = threading.Event()

    # -- recorder
    def start_recorder(self):
        if self.rec:
            return
        self.elsewhere = recorder.running_elsewhere(self.store.directory)
        if self.elsewhere:
            return
        self.rec = self.make_recorder()
        self.rec.start()
        self._watching = threading.Event()
        threading.Thread(target=self._watch, args=(self._watching,), name="taset-terminal-watch", daemon=True).start()

    def stop_recorder(self):
        self._watching.set()
        if self.rec:
            self.rec.stop()
            self.rec = None

    def status(self):
        return self.rec.status() if self.rec else None

    def line(self):
        return describe(self.ui, recorder.settings(self.store), self.status(), self.elsewhere)

    def _watch(self, stop):
        """Say so when recording stops or starts again, even while the prompt is waiting."""
        from .store import Store
        own = Store(self.home, self.workspace)  # SQLite connections stay on the thread that opened them
        try:
            while not stop.wait(2):
                rec = self.rec
                if not rec:
                    return
                cfg, status = recorder.settings(own), rec.status()
                state = status["state"] if cfg["on"] else "off"
                self.ui.title(window_title(cfg, status))
                loud = (recorder.NO_PERMISSION, "error", recorder.ELSEWHERE)
                if self._seen is not None and state != self._seen and (state in loud or self._seen in loud):
                    self.ui.say("\n" + describe(self.ui, cfg, status))
                self._seen = state
        finally:
            own.db.close()

    # -- commands
    def command(self, line):
        """Run one slash command. Returns False when the window should close."""
        ui, store = self.ui, self.store
        name, *words = line[1:].split()
        name = name.casefold()
        if name in ("quit", "exit", "q"):
            return False
        if name in ("help", "h", "?"):
            ui.say(HELP)
        elif name == "status":
            self.show_status()
        elif name == "record":
            self.record(words[0].casefold() if words else "")
        elif name == "pause":
            if not self.rec or not recorder.settings(store)["on"]:
                raise ValueError("nothing is recording here")
            minutes = int(words[0]) if words and words[0].isdigit() else None
            self.rec.pause(minutes)
            ui.say("  " + self.line())
        elif name == "resume":
            if self.rec:
                self.rec.resume()
            ui.say("  Carrying on.")
        elif name == "today":
            show_today(ui, store)
        elif name == "note":
            if not words:
                raise ValueError("write the note after /note")
            from .inputs import chunks
            from .store import uid
            text = line.split(None, 1)[1]
            store.ingest("Note " + datetime.now().strftime("%Y-%m-%d %H:%M"), list(chunks(text, "note")), uid(), False, "note")
            ui.say("  Saved (private).")
        elif name == "ask":
            self.ask_agent(words)
        elif name == "connect":
            self.connect(words)
        elif name == "share":
            choice = words[0].casefold() if words else ""
            if choice == "off":
                recorder.share(store, False)
                ui.say("  New recordings stay private from now on.")
            elif choice == "on":
                share_step(ui, store)
            else:
                ui.say("  New recordings are " + ("shared with agents." if recorder.settings(store)["share"] else "private.")
                       + "  Change with /share on or /share off")
        elif name == "apps":
            platform = self.platform or activity.default_platform()
            for app in activity.available_apps(platform):
                ui.say(f"    {app['name']}  " + ui.dim(app["app"]))
        elif name in ("exclude", "include"):
            if not words and name == "exclude":
                show_exclusions(ui, store)
            else:
                change_exclusion(ui, store, words, add=name == "exclude")
                if self.rec:
                    self.rec.nudge()
        elif name == "permissions":
            permission_step(ui, **self._permission())
            if self.rec:
                self.rec.nudge()
        elif name == "setup":
            setup(ui, store, self.home, self.workspace, self.prepare, self.find, self.register, **self._permission())
            self.start_recorder()
            if self.rec:
                self.rec.nudge()
        elif name == "reset":
            self.stop_recorder()
            store.db.close()
            self.erased = reset(self.home, ui) == 0
            if self.erased:
                return False
            from .store import Store
            self.store = Store(self.home, self.workspace)
            self.start_recorder()
        else:
            ui.say(f"  There is no /{name}. /help lists what works here.")
        return True

    def _permission(self):
        extra = dict(self.permission)
        if self.permitted and "check" not in extra:
            extra["check"] = self.permitted
        return extra

    def show_status(self):
        ui, store = self.ui, self.store
        cfg = recorder.settings(store)
        ui.say("  " + self.line())
        sources = store.sources()
        ui.say(f"  Memory: {len(sources)} item{'' if len(sources) == 1 else 's'}, {sum(1 for s in sources if s['agent'])} shared with agents, "
               f"in {_short(store.directory)}")
        ui.say("  New recordings: " + ("shared with agents" if cfg["share"] else "private"))
        if cfg["on"] and self.rec:
            ui.say(ui.dim("  " + KEEP_OPEN.split(". ")[0] + "."))

    def record(self, choice):
        ui, store = self.ui, self.store
        if choice == "off":
            recorder.configure(store, on=False)
            if self.rec:
                self.rec.nudge()
            ui.say("  Recording is off. What was recorded stays until you erase it.")
        elif choice == "on":
            if recorder.settings(store)["on"]:
                ui.say("  Recording is already on.")
            elif not turn_on(ui, store, self.prepare, **self._permission()):
                return
            self.start_recorder()
            if self.rec:
                self.rec.nudge()
            if self.elsewhere:
                ui.say("  " + self.line())
        else:
            ui.say("  " + self.line())

    def connect(self, words):
        from . import connect
        ui = self.ui
        if words and words[0].casefold() in connect.TITLES:
            if connect_agent(ui, self.home, self.workspace, words[0].casefold(), self.register):
                share_step(ui, self.store)
            return
        agents_step(ui, self.store, self.home, self.workspace, self.find, self.register)

    def ask_agent(self, words):
        import argparse
        from . import cli, connect

        agent = words.pop(0).casefold() if words and words[0].casefold() in ("claude", "codex", "gemini", "hermes") else None
        if not words:
            raise ValueError("write the question after /ask, for example: /ask what did I work on this morning?")
        if agent is None:
            find = self.find or (lambda client: connect.find_cli(client, connect.cli_environment()))
            agent = next((c for c in ("claude", "codex") if find(c)), None)
            if agent is None:
                raise ValueError("no Claude Code or Codex was found on this Mac; type the question without /ask to search")
        self.ui.say(self.ui.dim(f"  Asking {connect.TITLES.get(agent, agent)}…"))
        cli.chat(argparse.Namespace(home=self.home, workspace=self.workspace, agent=agent, question=" ".join(words),
                                    cwd=None, allow_tools=False, timeout=300))

    # -- the loop
    def loop(self):
        ui = self.ui
        while True:
            try:
                line = ui.ask(ui.bold("› ") if ui.tty else "> ")
            except (EOFError, KeyboardInterrupt):
                ui.say()
                return
            try:
                if not line:
                    ui.say("  " + self.line())
                elif line.startswith("/"):
                    if not self.command(line):
                        return
                elif line.casefold() in ("quit", "exit", "help", "status"):
                    if not self.command("/" + line):
                        return
                else:
                    answer(ui, self.store, line)
            except KeyboardInterrupt:
                ui.say()
            except (ValueError, OSError) as error:
                ui.say("  " + ui.bad(str(error)))
            except Exception as error:  # one failed command must not end the recording
                ui.say("  " + ui.bad(f"That did not work: {error}"))


def _hang_up():
    """Closing the window or `kill` should end like Ctrl+C, so the recorder says it stopped."""
    def stop(*_):
        raise KeyboardInterrupt
    for name in ("SIGHUP", "SIGTERM"):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), stop)
            except (ValueError, OSError):  # not the main thread
                pass


def _rescrub(home, workspace):
    """Its own connection, small transactions: recording and the prompt carry on. If taset quits first,
    the rules version is not raised yet and it continues next time."""
    from .store import Store

    store = Store(home, workspace)
    try:
        store.rescrub()
    except Exception:  # noqa: BLE001  (tried again on the next start)
        pass
    finally:
        store.db.close()


def run(home, workspace, ui=None, again=False, **options):
    """`taset` with nothing after it (``again`` asks the first-run questions once more)."""
    from .store import Store

    ui = ui or Screen()
    home = str(Path(home).expanduser())
    store = Store(home, workspace)
    session = Session(ui, home, workspace, store, **options)
    _hang_up()
    try:
        first = again or store.setting(SETUP_DONE) is None
        if first:
            try:
                setup(ui, store, home, workspace, session.prepare, session.find, session.register, **session._permission())
            except (EOFError, KeyboardInterrupt):
                ui.say()
                ui.wrap("Setup stopped. Nothing is recording. Run taset again to continue.")
                return 1
        else:
            ui.say(ui.bold(f"Taset Neo {__version__}") + ui.dim(f"  ·  {_short(store.directory)}"))
        if store.rescrub_needed():
            ui.wrap(ui.dim("Removing passwords and keys from older memory with this version's privacy rules, "
                           "in the background. Agents already get scrubbed answers meanwhile."))
            threading.Thread(target=_rescrub, args=(home, workspace), name="taset-rescrub", daemon=True).start()
        from . import folding, retention
        if not folding.active(store.db) and retention.size(store) > 200e6:
            ui.wrap(ui.dim(f"Memory uses {retention.size(store) / 1e9:.1f} GB. `taset compact` makes it much smaller "
                           "and forgets nothing. Close other Taset windows first; they need this version afterwards."))
        session.start_recorder()
        cfg = recorder.settings(store)
        waited = 0.0
        while session.rec and cfg["on"] and waited < 1.5 and session.status()["state"] == "starting":
            time.sleep(0.05)  # so the first line says what is really happening
            waited += 0.05
        ui.title(window_title(cfg, session.status(), session.elsewhere))
        ui.say(session.line())
        if cfg["on"] and session.rec and not first:
            ui.say(ui.dim("Keep this window open to keep recording. Ctrl+C stops it."))
        ui.say(ui.dim(activity.OWN_TEXT))
        ui.say()
        session.loop()
    finally:
        was_on = bool(session.rec) and recorder.settings(session.store)["on"] if not session.erased else False
        saved = (session.status() or {}).get("saved", 0)
        session.stop_recorder()
        ui.title("")
        try:
            session.store.db.close()
        except Exception:
            pass
        if was_on:
            ui.say(f"Recording stopped ({saved} saved in this window). Start again with: taset")
    return 0


def record(home, workspace, ui=None, platform=None, permitted=None, tick=5, rounds=None):
    """`taset record`: the recorder alone, for a spare tab. Ctrl+C stops it."""
    from .store import Store

    ui = ui or Screen()
    home = str(Path(home).expanduser())
    store = Store(home, workspace)
    try:
        cfg = recorder.settings(store)
        if not cfg["on"]:
            ui.wrap("Recording is not turned on yet. Run taset once: it shows what is recorded and asks first.", "")
            return 2
        if recorder.running_elsewhere(store.directory):
            ui.wrap("Another Taset on this Mac is already recording, so this one did not start.", "")
            return 2
        if platform is None and not reader_ready(ui):
            return 2
        rec = recorder.Recorder(home, workspace, platform=platform, permitted=permitted)
        _hang_up()
        rec.start()
        ui.say(ui.dim("Recording while this runs. Ctrl+C stops it."))
        last, done = None, 0
        try:
            while rounds is None or done < rounds:
                status = rec.status()
                line = describe(ui, recorder.settings(store), status, prompt=False)
                ui.title(window_title(cfg, status))
                if ui.tty:
                    with ui.lock:
                        ui.out.write("\r\033[K" + line)
                        ui.out.flush()
                elif status["state"] != last:
                    ui.say(line)
                last = status["state"]
                done += 1
                time.sleep(tick)
        except KeyboardInterrupt:
            pass
        saved = rec.status()["saved"]
        rec.stop()
        ui.title("")
        ui.say(("\n" if ui.tty else "") + f"Recording stopped ({saved} saved).")
        return 0
    finally:
        store.db.close()


# ---------------------------------------------------------------- reset

KEPT = ("cli",)  # the Terminal installer keeps the program itself in the same folder


def _size(path):
    total = 0
    for folder, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                pass
    return total


def _human(size):
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit in ("bytes", "KB") else f"{size:.1f} {unit}"
        size /= 1024


def _forget_keychain(workspace):
    """Remove a workspace's entry from the macOS Keychain, if it kept its key there."""
    from .keys import PREFIX
    try:
        data = (workspace / "workspace.key").read_bytes()
        if not data.startswith(PREFIX):
            return
        mode, account = data[len(PREFIX):].split(b"\n", 1)[0].decode().split("/", 1)
        if mode == "keychain" and account:
            from keyring.backends.macOS import Keyring
            Keyring().delete_password("Taset Neo", account)
    except Exception:
        pass


def reset(home, ui=None, yes=False):
    """Erase everything Taset remembers in ``home``. 0 erased or nothing there, 1 cancelled, 2 refused."""
    ui = ui or Screen()
    home = Path(home).expanduser()
    items = sorted(p for p in home.iterdir() if p.name not in KEPT) if home.is_dir() else []
    if not items:
        ui.say(f"Nothing to reset: Taset remembers nothing in {_short(home)}.")
        return 0
    workspaces = [p for p in items if p.is_dir() and not p.is_symlink()
                  and ((p / "memory.db").exists() or (p / "workspace.key").exists())]
    if not workspaces:
        ui.wrap(f"{_short(home)} does not look like a Taset memory folder, so nothing was removed.", "")
        return 2
    if any(recorder.running_elsewhere(w) for w in workspaces):
        ui.wrap("Taset is recording right now. Quit it first (the app: its menu bar icon, then Quit; "
                "a terminal: Ctrl+C), then run taset reset again.", "")
        return 2
    size = sum(_size(p) if p.is_dir() and not p.is_symlink() else p.lstat().st_size for p in items)
    ui.wrap(f"This erases everything Taset remembers on this Mac: recordings, notes, meetings, settings and "
            f"your agreement to record ({_human(size)} in {_short(home)}). It cannot be undone. "
            f"The program stays installed.", "")
    if not yes:
        if not ui.tty:
            ui.wrap("Nothing was removed. To erase without being asked, run: taset reset --yes", "")
            return 2
        try:
            typed = ui.ask("Type reset to erase everything: ")
        except (EOFError, KeyboardInterrupt):
            typed = ""
            ui.say()
        if typed.casefold() != "reset":
            ui.say("Nothing was removed.")
            return 1
    for workspace in workspaces:
        _forget_keychain(workspace)
    failed = []
    for item in items:
        try:
            if item.is_dir() and not item.is_symlink():
                shutil.rmtree(item)
            else:
                item.unlink()
        except OSError as error:
            failed.append(f"{item.name}: {error}")
    if failed:
        ui.wrap("Some files could not be removed: " + "; ".join(failed), "")
        return 2
    ui.wrap("Erased. Taset is back to a fresh start and is not recording. Set it up again with: taset", "")
    ui.wrap("An agent you connected stays connected to the now empty memory. To remove that too: "
            "claude mcp list (or codex mcp list), then remove the entry that starts with taset-neo.", "")
    return 0
