# Changelog

Downloads and full notes are on the [releases page](https://github.com/taset-neo/taset/releases).

## Unreleased

- Fixed: the server container left out the password filter's rules, so it stopped with an error on text that held a
  password or key. Rebuild the container to get this.

## 0.7.5 (28 December 2026)

- **Smaller memory.** Free up space (`taset compact`) keeps repeated text once and compresses the rest. Nothing is
  forgotten or summarized. Update the app and the Terminal version first: 0.7.4 and older cannot open a compacted
  memory.
- **Better search** in new and compacted memories: rare words count more, newer facts come first, and copies of one
  page no longer fill the list.
- Agents can search with plain dates such as "yesterday", and an empty result suggests what to try next.
- Fixed: the one-line installer stopped with an error on Macs without `uv` or `pipx`.
- Fixed: listing the days of a very large memory took up to 28 seconds.
- Fixed on Windows: chats held inside Taset with Codex could be read back as shared agent work, and two recorders
  could run at once.
- Added `taset --version`.

## 0.7.4 (15 December 2026)

- **Security:** a rebuilt filter for passwords and keys. It covers many settings, addresses, commands and key formats
  that 0.7.3 missed, and wrongly removes less ordinary text. Reported by Mike Dufour (Haven Digital).

## 0.7.3 (14 December 2026)

- **Security:** passwords and keys in prefixed settings, database addresses and Basic auth are removed before saving.
  Memory saved by earlier versions is cleaned once, in the background.

## 0.7.2 (13 December 2026)

- Claude Code finds Taset in every folder, not only the one it was connected in.
- The window no longer freezes on a large memory.

## 0.7.1 (12 December 2026)

- First public release.
