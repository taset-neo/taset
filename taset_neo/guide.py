"""How Taset works, for an agent that is helping its owner use it.

The memory server hands this out through one tool, so Claude Code or Codex can answer "how do I turn
recording on?", "why was nothing recorded?" or "how do I erase it?" with the real steps and with what is
true on this computer right now, instead of guessing. It holds no memory content.
"""

from __future__ import annotations

from . import __version__, recorder

RULES = (
    "You are guiding the owner; you are not the owner. Turning recording on, sharing recordings with agents and "
    "erasing memory each need the owner's own yes, typed by them into Taset. Tell them the command or the "
    "button and let them do it. Never run `taset reset`, and never answer Taset's questions for them. "
    "You may run commands that only read: taset health, taset doctor, taset activity status, taset timeline."
)

TOPICS = {
    "overview": (
        "Taset Neo keeps a private memory of the owner's workday on this computer. While it runs it reads the "
        "words in the front window every few seconds and saves them encrypted in ~/.taset-neo. No video, no "
        "screenshots, no keystrokes, no clipboard, no password fields. There is no account and nothing is "
        "uploaded. Agents see only what the owner shares, and every read is logged.\n"
        "There are two ways to run it and they share one memory: the Mac app (menu bar icon, records while the "
        "app is open) and the terminal (`taset`, records while that terminal window is open). Only one of them "
        "records at a time."
    ),
    "start": (
        "Terminal: run `taset`. The first run explains what is recorded and asks whether to record at all, "
        "walks through the macOS permission, then offers to connect Claude Code or Codex. After that the window "
        "is the recorder: keep it open to keep recording; Ctrl+C or closing it stops recording. Run `taset` "
        "again to carry on. `taset record` is the recorder alone, for a spare tab.\n"
        "App: open Taset Neo, follow the welcome steps, and it records while the app is open.\n"
        "To change the answer later: in the terminal `/record on` or `/record off`; in the app, the Recording page."
    ),
    "permissions": (
        "macOS decides which program may read the screen, with one switch: System Settings, Privacy & Security, "
        "Accessibility (called Device Control and Data Access on macOS 27 and later).\n"
        "Terminal: the permission belongs to the terminal program Taset runs in (Terminal, iTerm, …), so that "
        "is the name to switch on. It then covers everything run from that terminal. In `taset`, type "
        "`/permissions`: it opens the right page and notices when the switch is on. If the terminal is not in "
        "the list, press + and add it. If the switch is on and nothing happens, quit the terminal program, open "
        "it again and run `taset`.\n"
        "App: the switch is for Taset Neo itself; the app's Recording page has an Allow button that opens the page.\n"
        "Screen Recording permission is optional. It is only used for apps that expose no text, to recognise the "
        "words in that one window; the picture is thrown away.\n"
        "Only the owner can turn these switches on. Do not try to change them with commands."
    ),
    "sharing": (
        "Recordings are private until the owner shares them. A connected agent finds nothing in private "
        "recordings. Terminal: `/share on` shows exactly what sharing means and asks; `/share off` stops sharing "
        "new recordings. App: Recording page, 'Share recordings with agents'. What an agent reads is sent to that "
        "agent's provider under the owner's account. `taset audit` lists what agents read."
    ),
    "connect": (
        "Connecting gives an agent the search tools. Terminal: `/connect` inside `taset`, or `taset connect "
        "claude` / `taset connect codex`. Claude Code connects one project folder at a time, so run it in each "
        "project folder where it should work. `taset connect claude --check` shows whether the connection is "
        "healthy without changing anything. App: the Connections page."
    ),
    "ask": (
        "In `taset`, typing a question searches everything, private included, and shows where each line came "
        "from. `/today` summarises the day, `/note <text>` saves a note. From a shell: `taset context \"words\"`, "
        "`taset timeline today`, `taset recap today`. An agent uses activity_summary for 'what was I doing' and "
        "context_search for something specific."
    ),
    "exclude": (
        "Password managers and sign-in, sign-up, password and payment pages are always skipped. To leave out "
        "more, in `taset`: `/exclude app <name>` or `/exclude site <address>`, `/exclude` to see the list, "
        "`/apps` to see the names of open apps, `/include app|site <name>` to undo. `/pause 30` stops reading "
        "for 30 minutes and `/resume` carries on. App: Recording page."
    ),
    "reset": (
        "`taset reset` erases everything Taset remembers on this computer (recordings, notes, settings, the "
        "agreement to record) after the owner types the word reset. It cannot be undone and it keeps the program "
        "installed. Quit the app or the recording terminal first. To delete one thing instead: `taset sources` "
        "then `taset delete <id>`. `taset keep` sets how long recordings are kept. "
        "To remove the program: `uv tool uninstall taset-neo`, `pipx uninstall taset-neo`, or delete "
        "~/.taset-neo/cli and ~/.local/bin/taset, whichever way it was installed; the app goes in the Trash."
    ),
    "troubleshooting": (
        "Nothing recorded: check `recording` in this tool's answer. 'off' means the owner has not turned it on. "
        "'not_running' means neither the app nor a `taset` terminal is open, so nothing is reading. "
        "'no_permission' means the macOS switch is off (see permissions). 'paused' means the owner paused it.\n"
        "An agent finds nothing but the owner sees results in `taset`: the recordings are private (see sharing).\n"
        "'Another Taset is already recording': the app and a terminal are both open; that is fine, one records.\n"
        "'Reading the screen needs Apple's command line tools': run `xcode-select --install` once, then `taset`.\n"
        "`claude` or `codex` not found when connecting: install that agent, or run the connect command from a "
        "terminal where it works.\n"
        "A gap in the day usually means recording was off, paused, the Mac was asleep, or the front window was an "
        "excluded app or Taset itself.\n"
        "`taset doctor` checks the memory file; `taset health` shows what was captured and when."
    ),
}


def state(store):
    """What is true on this computer now. Settings and counts only, never content."""
    from .agent import _recording

    cfg = recorder.settings(store)
    sources = store.sources()
    return {
        "version": __version__,
        "recording_turned_on": cfg["on"],
        "recording_allowed_by_policy": cfg["allowed"],
        "recording": _recording(store),
        "new_recordings_shared_with_agents": cfg["share"],
        "items_in_memory": len(sources),
        "items_shared_with_agents": sum(1 for s in sources if s["agent"]),
        "seconds_between_readings": cfg["interval"],
        "excluded_apps": len(cfg["apps"]),
        "excluded_sites": cfg["sites"],
    }


def next_step(now):
    """The one thing most worth telling the owner."""
    recording = now["recording"].get("state")
    if not now["recording_allowed_by_policy"]:
        return "Recording is turned off by the organization's policy on this device. Notes and imports still work."
    if not now["recording_turned_on"]:
        return ("Recording is off. If the owner wants it, they run `taset` in a terminal (or open the app); it "
                "shows what is recorded and asks first.")
    if recording == "no_permission":
        return ("Recording is on but macOS has not allowed reading the screen. Walk the owner through the "
                "permissions topic; in `taset` they can type /permissions.")
    if recording in ("not_running", "unknown"):
        return ("Recording is on, but Taset is not running, so nothing is being read now. The owner runs `taset` "
                "and keeps that window open, or opens the app.")
    if recording == "paused":
        return "Recording is paused by the owner. /resume in `taset`, or Resume in the app's menu bar icon."
    if recording == "error":
        return "Recording stopped with an error. Ask the owner to run `taset` again and read the status line."
    if not now["new_recordings_shared_with_agents"] and not now["items_shared_with_agents"]:
        return ("Recording works, but nothing is shared with agents, so you cannot read it. If the owner wants "
                "that: /share on in `taset`, or the Recording page in the app.")
    return "Everything is working: Taset is recording and you can search what the owner shared."


def guide(store, topic=""):
    """The live state plus one topic, or the list of topics with the overview."""
    now = state(store)
    answer = {"now": now, "next_step": next_step(now), "rules_for_you": RULES}
    name = (topic or "").strip().casefold()
    if name in TOPICS:
        answer["topic"] = name
        answer["text"] = TOPICS[name]
    else:
        if name:
            answer["note"] = f"There is no topic called {topic!r}."
        answer["text"] = TOPICS["overview"]
        answer["topics"] = sorted(TOPICS)
        answer["hint"] = "Call again with one topic for the exact steps."
    return answer
