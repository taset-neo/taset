# Taset Neo

<!-- mcp-name: io.github.taset-neo/taset -->

**Your agents finally know what you did yesterday.**

Taset Neo keeps a private, searchable record of your workday on your own computer, so you and the AI agents you
work with (Claude Code, Codex and others) can ask about it later. It reads the **words** in the window in front
of you. Its everyday recording keeps no screenshots, video or sound. It has no account and uploads nothing.

**Status:** early beta, macOS first (Apple silicon, macOS 26). A Windows preview exists but has had far less
testing. Expect rough edges and please report them.

**Using Claude Code or Codex?** Give it the link to this repository and say "install this". It follows the
[For agents](#for-agents) steps, asks whether you want the app or the Terminal version, and connects itself.

**Watch:** [the 30-second film](https://github.com/taset-neo/taset/releases/download/v0.7.1/taset-launch.mp4) shows what it does.

## What it does

- **Remembers.** About every ten seconds it saves the text of the front window, with the app, window title,
  page address and time. It slows down when you are idle.
- **Answers with the source.** Search, a day's timeline, a day's recap. Every line points back to the moment
  it came from.
- **Stays small.** Free up space shrinks a large memory without forgetting anything. A real one of 950,000 excerpts
  went from 3.36 GB to 567 MB.
- **Gives your agents context.** A local MCP server lets an agent you connected search what you chose to share.
  Every read is logged, and you can see what each agent read.

## What it records, and what it never does

- Text only, read through macOS Accessibility (what screen readers use). For the few apps that expose no text,
  you can allow Screen Recording so it can recognise the words in that one window; the picture is discarded.
- Everything stays in one folder on your Mac, `~/.taset-neo`, with the excerpts encrypted. The key sits beside them unless you move it to the Keychain (`taset protect-key keychain`). Delete that folder and it is gone.
- You choose apps and sites to leave out. Passwords, keys and tokens that Taset recognizes are removed before anything is saved. No filter catches all of them, so leave out apps that show secrets, such as a password manager.
- Sound is recorded only during a meeting recording you start yourself, after confirming that everyone agreed. Its
  audio, and window pictures if you turn those on, stay unencrypted in a folder you pick.
- An AI provider sees only the excerpts that an agent you connected reads, under your own account with them.
  Nothing is shared with agents until you turn sharing on.

## Install

### The app (Mac)

Download the disk image from the releases page and double-click **Install Taset Neo**. This beta is signed by
the author, not through Apple, so macOS asks before opening it: System Settings → Privacy & Security →
**Open Anyway**.

### With your agent

Give Claude Code or Codex the link to this repository and say "install this", or paste:

```text
Install Taset Neo from https://github.com/taset-neo/taset for me. Follow the "For agents" section of its README exactly.
```

It asks whether you want the app or the Terminal version, installs it and connects itself. Recording stays off
until you say yes yourself.

### The Terminal

```sh
curl -fsSL https://raw.githubusercontent.com/taset-neo/taset/main/install.sh | sh
```

or, from a copy of this repository, `TASET_SOURCE=. sh install.sh`. It needs Python 3.11 or later and, on a Mac,
Apple's command line tools (`xcode-select --install`); it says so if either is missing. It installs only for
your user, and you can read [`install.sh`](https://github.com/taset-neo/taset/blob/main/install.sh) before running it. Then run:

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

## Update

- **The app:** quit Taset, download the disk image again and double-click **Install Taset Neo**. Your memory and the
  macOS permissions stay.
- **The Terminal:** run the install line again. Then start new sessions in your agents.

What changed in each version is in [the changelog](https://github.com/taset-neo/taset/blob/main/CHANGELOG.md).

## Keep it small

Press **Settings → Free up space** in the app, or run `taset compact`. Text that repeats (menus, sidebars) is kept
once and the rest is compressed. No AI rewrites or summarizes anything, and nothing leaves your computer. It takes
about a minute and a half for each gigabyte, checks for free disk space first, and finishes completely or changes
nothing. Taset never does it by itself.

**Before the first time:** update the app and the Terminal version to 0.7.5 or later, quit them, and restart your
agents. Version 0.7.4 and older cannot open a compacted memory.

To keep less instead, choose how long recordings stay: `taset keep 90` deletes recordings older than 90 days. Notes
and imports always stay.

## More commands

```sh
taset health                         # what is in memory, and whether recording is working
taset context "pricing we agreed"    # search, with citations
taset timeline 2026-12-01            # one day, oldest first
taset recap 2026-12-01               # decisions, commitments and open questions that day
taset connect claude                 # give Claude Code access, in every folder
taset connect codex                  # give Codex access
taset compact                        # make a large memory smaller, forgetting nothing
taset keep status                    # how long recordings are kept
taset doctor                         # check that everything works
taset --version                      # which version you have
```

## How an agent decides what to read

Taset does not push anything to an agent. Connecting adds a small set of tools and a short instruction: when
you mention past work, search before answering. The agent then searches by the words in your question (and can
narrow by date, such as "yesterday", or by kind of source), reads the excerpts that match, and cites them. It is not tied to a folder
or repository: once connected, the agent has it in every folder you open it in.
An agent only ever sees sources you have shared with agents.

### How well search works

`checks/memory_eval.py` asks 31 questions about made-up workdays through the real agent connection, with three
different random fillings. In 0.7.5 the right evidence came back for 94% of them, compared with 71% for standard
keyword search (BM25), and nothing private came back. Questions that need two or three sources are the weak spot, at
67%. We wrote both the questions and the code, so treat this as our own check, not an independent one. This ranking
applies to new memories and ones you have compacted.

The same connection carries a guide to Taset itself. Ask your agent "how do I turn recording on?", "why was
nothing recorded this morning?" or "how do I erase everything?" and it answers with the real steps and with what
is true on your computer right now. It guides; turning recording or sharing on, and erasing, stay yours to do.

## For agents

You are an AI agent and a person gave you this repository, or asked you to install Taset Neo. Do these in order
and report each result in plain words.

1. Say in one sentence what Taset does (see the top of this file) and that it records nothing until they agree.
2. Ask which way they want it, and wait for the answer:
   - **The app** (recommended on a Mac): a normal Mac app with a window and a menu bar icon. You download it,
     they double-click to install it.
   - **The Terminal**: one command, no app. It records while a terminal window stays open. Needs Python 3.11 or
     later.

   If they don't mind, use the app on a Mac and the Terminal anywhere else.

### If they chose the app (Mac)

3. Download and check it, then open the disk image:
   ```sh
   cd ~/Downloads && curl -fLO https://github.com/taset-neo/taset/releases/latest/download/Taset-Neo-Mac.dmg \
     && curl -fLO https://github.com/taset-neo/taset/releases/latest/download/Taset-Neo-Mac.dmg.sha256 \
     && shasum -a 256 -c Taset-Neo-Mac.dmg.sha256 && open Taset-Neo-Mac.dmg
   ```
   If the check fails, stop and say so. Do not open the file.
4. Tell them to double-click **Install Taset Neo** in the window that opened. If macOS says it can't check the
   app, they go to System Settings → Privacy & Security → **Open Anyway**. That click is theirs; don't do it for
   them. Wait until they say it's installed (`/Applications/Taset Neo.app` exists).
5. Connect yourself (this works in every folder, so where you run it doesn't matter):
   `"/Applications/Taset Neo.app/Contents/MacOS/taset-cli" connect claude` if you are Claude Code, or
   `... connect codex` if you are Codex. Then run the same command with `--check` and report `next_step`.
6. Hand over: they open Taset Neo and follow its setup. It explains what is recorded, asks whether to record at
   all, and walks them through the one macOS permission. Don't answer those questions for them.

### If they chose the Terminal

3. Install it: `curl -fsSL https://raw.githubusercontent.com/taset-neo/taset/main/install.sh | sh`. It installs for this user only. If it reports that
   Python 3.11 or later is missing, tell the person how to install Python and stop. If `taset` is not found
   afterwards, use the path the installer printed (usually `~/.local/bin/taset`).
4. Connect yourself (this works in every folder): `taset connect claude` if you are Claude
   Code, `taset connect codex` if you are Codex. Then run the same command with `--check` and report
   `next_step`.
5. Hand over. Do not run `taset`, `taset record` or `taset reset`, and do not answer Taset's questions:
   agreeing to be recorded is the person's own decision. Tell them to open their own terminal, run `taset`, and
   answer its questions. Mention that macOS will ask them to allow their terminal app once, and that recording
   runs only while that window stays open.

### After either

When they say setup is done, start a new session if the Taset tools are not visible yet, call `taset_guide`,
and tell them its `next_step`. Use `taset_guide` for any later question about Taset itself.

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
| `checks/` | Benchmarks, such as how well search finds things. |
| `desktop/` | Packaging, the installer, and scripted checks of the app's main journeys. |
| `site/` | The product page. |

## Licence

MIT, see `LICENSE`. The agent logos in `taset_neo/logos/` belong to their owners and are used only to name
each agent; see the notice in that folder.
