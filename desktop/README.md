# Native desktop distribution

The Qt window and the bundled `taset-cli` open the same encrypted workspace. The desktop calls the memory service in-process. Only a user-started remote service listens on a network interface. The character artwork comes from Tacet’s original Mira sprite sheet. Screenpipe’s goal-oriented onboarding and its links back to sources informed the interaction design.

## Build on each target OS

Use Python 3.13 with a virtual environment on Apple silicon or on 64-bit Windows. The Mac app runs on macOS 26 or later on Apple silicon (`MINIMUM_MACOS` in `Taset.spec`: PySide6 6.12 is built for macOS 26), and `verify.py` fails a build containing any binary that needs a newer macOS. Install the Swift command-line tools on the Mac build machine. Windows installer builds also require Inno Setup 6.

```sh
python -m pip install ".[desktop]" "pyinstaller>=6.20,<7"
# macOS: keep development artifacts outside application search
python -m PyInstaller --distpath dist.noindex --noconfirm desktop/Taset.spec
python desktop/verify.py "dist.noindex/Taset Neo.app/Contents/MacOS"

# Windows
python -m PyInstaller --noconfirm desktop/Taset.spec
python desktop/verify.py
```

The Mac bundle includes compiled Swift helpers for local OCR, speech and window capture. Windows uses its installed OCR languages for PNG, JPEG and TIFF imports. On Windows, import a transcript for audio and video. The Windows installer runs per user and places a shortcut in Start. Uninstalling the program preserves the workspace.

Claude Code receives a project-local MCP registration. Codex registers a named MCP server in its client configuration. Both launch the packaged console over standard input/output and retrieve only sources shared with agents. Text explicitly retrieved by an external model goes to that model under its own account and retention settings.

Release builds are tested on macOS and Windows, including the packaged CLI and window. Mac releases are signed with one stable certificate, so macOS keeps its permissions across updates, but they are not notarized by Apple. A build you make yourself has an ad-hoc signature, and macOS asks for the permissions again after each one. `desktop/sign-mac.sh` signs with your own identity.

Run from source (`python -m taset_neo.desktop`), macOS attributes the Accessibility permission to the program that started Python, usually your terminal. The permission guide then says “Taset is running from your terminal, so the terminal needs this”, which is correct for a source run; the packaged app asks for itself.

## Meeting memory

Open **Capture → Record a meeting** and select the meeting window, duration, and a recording folder. Confirm everyone has agreed. Mac captures audio from the selected application on macOS 15 or later. Windows records the default output device, which includes sounds from other apps. Both record the microphone separately unless you turn off **Also record my microphone** (or pass `--no-microphone` to `taset meeting record`): then only the meeting output and the selected window are captured, the microphone is never opened, asked for or saved, no microphone file is written, and Capture health does not warn about a missing microphone track. Earlier recordings and the default (both channels) are unchanged. Screen text is periodically read from the selected window. Audio and screen text stay in the local folder you picked as unencrypted originals. Workspace source deletion removes the searchable copy. Delete originals separately if you no longer need them.

After stopping, open **Memory** and search for a phrase that was visible or spoken. Each hit identifies its channel and links to the evidence. Native Mac speech transcription requires macOS 26 or later and the installed speech assets. Alternatively install whisper.cpp, put `whisper-cli` on PATH and set `TASET_WHISPER_MODEL` to a downloaded model on disk. Windows meeting transcription uses that local option. If transcription fails you can retry with `taset meeting index DIRECTORY`. New sources are private until shared.

## Learning and team handoffs

In Memory, select a result and copy its citation. **Traces → Review decision examples** associates a task and the reviewer's outcome with that citation. Reserve whole sources for testing. When you have two training outcomes and reserved examples, run the evaluation to see which decisions were correct, wrong, or too ambiguous to answer. Use `taset decisions suggest TASK TEXT` to see which training example supports a new suggestion. The predictor compares words and can miss negation and business-specific distinctions. Suggestions confer no permission to act.

**Traces → Share selected evidence** previews the excerpts and metadata for review before you write the file. Recipients can import it as private observations. The digest checks integrity. Exported files are independent copies. Workspace expiry or deletion cannot recall a file someone already received.

For screen memory, turn on **Settings → Record my screen continuously**. Taset reads the window in front about every 10 seconds, skips excluded apps and sites, and keeps each reading's text with its time, app and window. Mac reads the app's own text through Accessibility and recognises text in that one window only when the app exposes almost none. Windows uses local OCR. No screenshots are kept. If macOS stops allowing it, the menu bar light turns red, Today shows a banner, and recording starts again by itself once allowed. To record chosen apps for a bounded time from a terminal, use `taset activity start --app BUNDLE_ID`. With quiet learning enabled, a recurring transition between the same apps and window titles on three distinct days can surface in Suggestions.

Use **Traces → Manage team signers** to get your workspace public key. A teammate pins that key after confirming its fingerprint through a second channel. The sender selects the signing checkbox on export. The recipient uses **Verify and import a signed trace**. Signature verification identifies the workspace key that signed the exported bytes. Signer revocation blocks future verified imports. The CLI exposes these controls under `taset team-trace`. Identity and trust are managed in each workspace; possession of a file does not confer workspace access.

The meeting dialog can also keep images of the selected window when its appearance changes. This option starts off. The session limits these files to 128 MiB in total. In Memory, use **View captured window image** on a matching excerpt. Images with no recognized text can be found by searching for “window image” and the app name.
