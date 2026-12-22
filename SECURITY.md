# Security

Taset Neo reads the text of your screen, so security reports matter more than usual.

Please report a vulnerability privately through GitHub: **Security → Report a vulnerability** on this
repository. Don't open a public issue for it. You will get a reply within a few days.

What counts: anything that lets another app, user or website read the memory folder, the workspace key or the
audit log; anything that sends memory off the computer without the owner turning that on; anything that lets a
connected agent read sources the owner did not share; credentials surviving into memory.

## Thanks

People who reported a security problem to us:

- **Mike Dufour (Haven Digital)**, [@mikebillnova-create](https://github.com/mikebillnova-create): reported
  credentials being saved into memory, and re-tested our first fix (fixed in 0.7.3 and 0.7.4, December 2026).
