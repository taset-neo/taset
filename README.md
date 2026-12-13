# Taset Neo

**Your agents finally know what you did yesterday.**

Taset Neo keeps a private, searchable record of your workday on your own computer, so you and the AI agents you
work with (Claude Code, Codex and others) can ask about it later. It reads the **words** in the window in front
of you. It keeps no screenshots and no video, has no account, and uploads nothing.

**Status:** early beta, macOS first (Apple silicon, macOS 26). A Windows preview exists but has had far less
testing. Expect rough edges and please report them.

**Watch:** [the 30-second film](https://github.com/taset-neo/taset/releases/download/v0.7.1/taset-launch.mp4) shows what it does.

## What it does

- **Remembers.** About every ten seconds it saves the text of the front window, with the app, window title,
  page address and time. It slows down when you are idle.
- **Answers with the source.** Search, a day's timeline, a day's recap. Every line points back to the moment
  it came from.
- **Gives your agents context.** A local MCP server lets an agent you connected search what you chose to share.
  Every read is logged, and you can see what each agent read.

## What it records, and what it never does

- Text only, read through macOS Accessibility (what screen readers use). For the few apps that expose no text,
  you can allow Screen Recording so it can recognise the words in that one window; the picture is discarded.
- Everything stays in one folder on your Mac, `~/.taset-neo`, with the excerpts encrypted. The key sits beside them unless you move it to the Keychain (`taset protect-key keychain`). Delete that folder and it is gone.
- You choose apps and sites to leave out. Passwords, keys and tokens are removed before anything is saved.
- An AI provider sees only the excerpts that an agent you connected reads, under your own account with them.
  Nothing is shared with agents until you turn sharing on.

## Install

### The app (Mac)

Download the disk image from the releases page and double-click **Install Taset Neo**. This beta is signed by
the author, not through Apple, so macOS asks before opening it: System Settings → Privacy & Security →
**Open Anyway**.

### With your agent

Paste this into Claude Code or Codex and it does the install for you:

```text
Install Taset Neo from https://github.com/taset-neo/taset for me. Follow the "For agents" section of its README exactly.
```

It installs the program and connects itself. Recording stays off until you run `taset` and say yes yourself.

### The Terminal

```sh
curl -fsSL https://raw.githubusercontent.com/taset-neo/taset/main/install.sh | sh
```

or, from a copy of this repository, `TASET_SOURCE=. sh install.sh`. It needs Python 3.11 or later and, on a Mac,
Apple's command line tools (`xcode-select --install`); it says so if either is missing. It installs only for
your user, and you can read [`install.sh`](install.sh) before running it. Then run:

```sh
taset
```

The first run tells you what is and is not recorded and asks whether to record at all. If you say yes it walks
you through the one macOS switch, then offers to connect Claude Code or Codex. After that the window is the
recorder:

- **It records while the window is open.** Close it or press Ctrl+C and recording stops. Run `taset` again to
  carry on. `taset record` is the same recorder with no prompt, for a spare tab.
- **Type a question** to search your memory, with where each line came from. `/help` lists the rest: `/status`,
  `/pause`, `/today`, `/note`, `/exclude`, `/connect`, `/share`, `/ask`.
- **`taset reset`** erases everything Taset remembers on this computer, after you type the word `reset`.

Two things to know on a Mac:

- macOS gives the permission to read the screen to the program Taset runs in, so the switch you turn on is for
  your terminal (Terminal, iTerm, …), and it covers everything else you run from that terminal too. The app asks
  for itself only.
- The window reader is built once from source, which needs Apple's command line tools. If they are missing,
  Taset says so and gives the command: `xcode-select --install`.

The app and the Terminal share one memory, and only one of them records at a time.

To remove the program: `uv tool uninstall taset`, `pipx uninstall taset`, or delete `~/.taset-neo/cli`
and `~/.local/bin/taset`, whichever way it was installed.

## More commands

```sh
taset health                         # what is in memory, and whether recording is working
taset context "pricing we agreed"    # search, with citations
taset timeline 2026-12-01            # one day, oldest first
taset recap 2026-12-01               # decisions, commitments and open questions that day
taset connect claude                 # give Claude Code access (run in your project folder)
taset connect codex                  # give Codex access
taset doctor                         # check that everything works
```

## How an agent decides what to read

Taset does not push anything to an agent. Connecting adds a small set of tools and a short instruction: when
you mention past work, search before answering. The agent then searches by the words in your question (and can
narrow by date or by kind of source), reads the excerpts that match, and cites them. It is not tied to a folder
or repository: Claude Code registers the connection per project folder, but the memory it searches is the same.
An agent only ever sees sources you have shared with agents.

The same connection carries a guide to Taset itself. Ask your agent "how do I turn recording on?", "why was
nothing recorded this morning?" or "how do I erase everything?" and it answers with the real steps and with what
is true on your computer right now. It guides; turning recording or sharing on, and erasing, stay yours to do.

## For agents

You are an AI agent and a person asked you to install Taset Neo. Do these in order and report each result.

1. Say in one sentence what Taset does (see the top of this file) and that it records nothing until they agree.
2. Install it: `curl -fsSL https://raw.githubusercontent.com/taset-neo/taset/main/install.sh | sh`. It installs for this user only. If it reports that
   Python 3.11 or later is missing, tell the person how to install Python and stop. If `taset` is not found
   afterwards, use the path the installer printed (usually `~/.local/bin/taset`).
3. Connect yourself, from the project folder the person works in: `taset connect claude` if you are Claude
   Code, `taset connect codex` if you are Codex. Then run the same command with `--check` and report
   `next_step`.
4. Stop there and hand over. Do not run `taset`, `taset record` or `taset reset`, and do not answer Taset's
   questions: agreeing to be recorded is the person's own decision. Tell them to open their own terminal, run
   `taset`, and answer its questions. Mention that macOS will ask them to allow their terminal app once, and
   that recording runs only while that window stays open.
5. When they say they have done it, start a new session if the Taset tools are not visible yet, call
   `taset_guide`, and tell them its `next_step`. Use `taset_guide` for any later question about Taset itself.

## Build from source

```sh
python3 -m venv .venv && .venv/bin/pip install -e ".[desktop,keychain]" pytest
.venv/bin/pytest -q
.venv/bin/taset-desktop
```

`desktop/Taset.spec` builds the Mac app with PyInstaller; `desktop/sign-mac.sh` signs it.

## Layout

| Path | What it is |
|---|---|
| `taset_neo/` | The whole product: store, recorder, search, agent server, desktop app. |
| `tests/` | The test suite. |
| `desktop/` | Packaging, the installer, and scripted checks of the app's main journeys. |
| `site/` | The product page. |

## Licence

MIT, see `LICENSE`. The agent logos in `taset_neo/logos/` belong to their owners and are used only to name
each agent; see the notice in that folder.
