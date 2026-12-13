"""Screen memory sessions: read the window in front, save its text as private, cited evidence.

One ``ActivitySession`` runs for a bounded time. Continuous recording (``recorder``) runs them back
to back for every app except exclusions; ``taset activity start`` runs one for chosen apps. Each
changed reading becomes one private, encrypted source (original time, app, window, method), with
the text joined into paragraphs. Pictures, when text recognition needs one, exist only in memory.
No keystrokes, clipboard or password fields are read, and permissions are never bypassed: a window
that is protected, minimized or loses focus mid-read is skipped and counted, and when macOS refuses
the session ends with state ``no_permission``.

    session = ActivitySession(store, ["com.apple.Safari"], seconds=600)
    shown = session.scope_text()          # show exactly this text to the user
    session.grant(shown)                  # only after an explicit yes
    threading.Thread(target=session.run).start()
    session.status()                      # structured, thread-safe snapshot
    session.pause(); session.resume(); session.stop()
"""
import argparse
import re
import hashlib
import sys
import threading
import time
from collections import OrderedDict, namedtuple
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from .inputs import chunks

MAX_SECONDS = 4 * 3600
MIN_INTERVAL, MAX_INTERVAL = 5, 300
MAX_APPS = 20
MAX_TEXT = 20000
MAX_SPANS = 400
MAX_OBSERVATIONS = 2000
RECENT_SIGNATURES = MAX_OBSERVATIONS
ERROR_LIMIT = 5
MIN_TEXT = 3
MINOR_CHANGE = 12  # fewer new characters than this since the window's last saved reading: a clock tick, not news
SOURCE_PREFIX = "Activity · "
IDENTITY_PREFIX = "activity:"

# Skip reasons (counted in status()["skipped"]).
NOT_ALLOWLISTED = "not_allowlisted"  # focused app is not on the allowlist (never captured)
NOT_FOCUSED = "not_focused"  # no allowlisted window is in front (macOS cannot tell why)
FOCUS_CHANGED = "focus_changed"  # focus moved before or after the capture; result discarded
UNAVAILABLE = "unavailable"  # minimized, protected, closed or OS refused the capture
UNREADABLE = "unreadable"  # captured but no readable text
EXCLUDED_SITE = "excluded_site"  # a web page on a site the person excluded (never saved)
IDLE_REASONS = (NOT_ALLOWLISTED, NOT_FOCUSED)
NO_PERMISSION = "no_permission"  # a session's final state when macOS refuses to let Taset read the screen
ALL = "*"  # every app except the excluded ones (continuous recording)

# A successful platform read. ``lines`` is a list of {"text", "bounds"?} (macOS) or None
# when only ``text`` is available (Windows OCR).
Reading = namedtuple("Reading", "app title captured_at text lines method url", defaults=(None,))


APP_NAMES = {
    "com.apple.safari": "Safari", "com.google.chrome": "Chrome", "company.thebrowser.browser": "Arc",
    "org.mozilla.firefox": "Firefox", "com.microsoft.edgemac": "Edge", "com.brave.browser": "Brave",
    "com.microsoft.vscode": "VS Code", "com.todesktop.230313mzl4w4u92": "Cursor", "dev.zed.zed": "Zed",
    "com.apple.dt.xcode": "Xcode", "com.tinyspeck.slackmacgap": "Slack", "com.microsoft.teams2": "Teams",
    "us.zoom.xos": "Zoom", "com.apple.mail": "Mail", "com.microsoft.outlook": "Outlook",
    "com.apple.notes": "Notes", "notion.id": "Notion", "md.obsidian": "Obsidian", "com.figma.desktop": "Figma",
    "com.linear": "Linear", "com.apple.terminal": "Terminal", "com.googlecode.iterm2": "iTerm",
    "com.microsoft.word": "Word", "com.microsoft.excel": "Excel", "com.microsoft.powerpoint": "PowerPoint",
    "com.apple.iwork.pages": "Pages", "com.apple.iwork.numbers": "Numbers", "com.apple.ical": "Calendar",
    "com.anthropic.claudefordesktop": "Claude", "com.openai.chat": "ChatGPT", "com.apple.finder": "Finder",
    "com.apple.preview": "Preview", "com.spotify.client": "Spotify", "com.apple.mobilesms": "Messages",
    "com.zendesk.desktop": "Zendesk", "com.hnc.discord": "Discord", "com.salesforce.desktop": "Salesforce",
}


def app_label(bundle):
    """A readable app name: com.tinyspeck.slackmacgap -> Slack; unknown bundles use their last part."""
    bundle = str(bundle or "")
    known = APP_NAMES.get(bundle.casefold())
    if known:
        return known
    if bundle.count(".") < 2:
        return bundle
    return installed_name(bundle) or bundle.rsplit(".", 1)[-1]


_NAMES = {}


def installed_name(bundle, find=None):
    """The installed app's own name for a bundle identifier (com.x.241012abc -> Comfy Desktop), asked from
    Spotlight once per app. None when it is unknown or this is not a Mac."""
    import sys
    if bundle in _NAMES:
        return _NAMES[bundle]
    name = None
    if (find or sys.platform == "darwin") and re.fullmatch(r"[A-Za-z0-9.-]+", bundle):
        try:
            if find is None:
                import subprocess
                find = lambda b: subprocess.run(  # noqa: E731
                    ["/usr/bin/mdfind", f"kMDItemCFBundleIdentifier == '{b}'"], capture_output=True, text=True,
                    timeout=3).stdout
            first = next((line for line in find(bundle).splitlines() if line.endswith(".app")), "")
            name = first.rsplit("/", 1)[-1].removesuffix(".app") or None
        except Exception:
            name = None
    _NAMES[bundle] = name
    return name


def site_of(url):
    from urllib.parse import urlsplit
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def site_excluded(url, sites):
    host = site_of(url or "")
    return bool(host) and any(host == s or host.endswith("." + s) for s in sites)


# Pages that ask for credentials, identity or payment details are never saved, on any site: these
# words as a part of the host (signin.aws.amazon.com) or a whole path segment (/checkout).
SENSITIVE_HOST_PARTS = {"signin", "login", "logon", "auth", "sso", "oauth", "idp", "signup", "accounts",
                        "account", "passport", "identity", "credentials", "checkout", "pay", "payments", "billing"}
SENSITIVE_PATH_PARTS = {"signin", "sign-in", "login", "log-in", "logon", "oauth", "oauth2", "authorize", "sso",
                        "saml", "signup", "sign-up", "register", "registration", "password", "reset-password",
                        "forgot-password", "2fa", "mfa", "otp", "verify", "checkout", "payment", "payments", "pay",
                        "billing",
                        # Pages that show API keys, tokens and secrets (they often reveal one when it is created).
                        "keys", "api-keys", "apikeys", "api_keys", "tokens", "personal-access-tokens", "secrets"}


SENSITIVE_TITLE = re.compile(
    r"\b(?:sign[ -]?in|log[ -]?in|sign[ -]?up|log on|create (?:an |your )?account)(?=\s*(?:$|[-|–—:·]|to\b|with\b))"
    r"|\b(?:verification code|two[- ]factor|one-time (?:code|password)|reset (?:your )?password)\b"
    r"|\b(?:API keys?|access tokens?|personal access tokens?|payment methods?)\b", re.I)
ADDRESS = re.compile(r"^(?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?(?:[/?#]\S*)?$", re.I)


def page_address(reading):
    """The web address of a reading: what the browser reported, else the address bar's text.

    While a page is loading, browsers may not report the address through Accessibility, but the
    address bar is still read as one of the first lines.
    """
    if reading.url and reading.url.startswith(("http://", "https://")):
        return reading.url
    for line in (reading.lines or [])[:12]:
        text = str(line.get("text", "")).strip()
        if " " not in text and ADDRESS.match(text):
            return text if text.startswith(("http://", "https://")) else "https://" + text
    return None


OWN_WINDOW = "Taset Neo ⏺"  # the title Taset gives its own terminal window, so memory never records itself
OWN_TEXT = "Ask about your work, or type /help."  # its opening line, for editors and tmux that keep their own title


def sensitive_window(title):
    """Window titles that name a sign-in, sign-up, password or payment step."""
    return bool(SENSITIVE_TITLE.search(title or ""))


def sensitive_page(url):
    """True for sign-in, sign-up, password, verification and payment pages, whatever the site."""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if not host:
        return False
    if any(label in SENSITIVE_HOST_PARTS for label in host.split(".")):
        return True
    return any(seg.lower() in SENSITIVE_PATH_PARTS for seg in parts.path.split("/") if seg)

SCOPE_FOOTER = (
    "Images stay in memory and are discarded; only recognized text is saved, as private "
    "encrypted items that are not shared with agents. No keystrokes or clipboard are "
    "read. Text visible in these apps (other tabs, chats, documents) may be saved. "
    "Nothing is captured while the window is minimized, protected, unfocused or capture "
    "is paused. Stop with Ctrl-C or Stop; saved items can be deleted at any time."
)


def paragraphs(lines, limit=1500):
    """Join screen lines into paragraphs by position: same left edge, next line just below.

    Text recognition returns one item per visual line, so a wrapped sentence arrives in pieces
    and a sidebar is interleaved with the page. Lines are joined only when they start at the
    same x (within 2% of the window) and the gap to the line above is under about 0.8 of a line
    height; anything else (another column, a new message) starts a new paragraph. Lines without
    a position stay as they are. Bounds are [x, y, width, height] as window fractions, y from top.
    """
    blocks = []
    for line in lines:
        text = str(line.get("text", "")).strip()
        if not text:
            continue
        b = line.get("bounds")
        box = list(b) if b and len(b) == 4 and b[2] > 0 and b[3] > 0 else None
        target = None
        if box:
            for block in reversed(blocks[-8:]):
                last = block["last"]
                if not last or len(block["text"]) + len(text) > limit:
                    continue
                gap = box[1] - (last[1] + last[3])
                if abs(box[0] - last[0]) < 0.02 and -0.3 * last[3] <= gap <= 0.8 * max(last[3], box[3]):
                    target = block
                    break
        if target is None:
            blocks.append({"text": text, "bounds": box, "last": box})
            continue
        if target["text"].endswith("-") and not target["text"].endswith(" -"):
            target["text"] = target["text"][:-1] + text
        else:
            target["text"] += " " + text
        x0, y0 = min(target["bounds"][0], box[0]), min(target["bounds"][1], box[1])
        x1 = max(target["bounds"][0] + target["bounds"][2], box[0] + box[2])
        y1 = max(target["bounds"][1] + target["bounds"][3], box[1] + box[3])
        target["bounds"], target["last"] = [x0, y0, x1 - x0, y1 - y0], box
    # Reading order: column by column (left edge to the nearest 5%), top to bottom within a column.
    if blocks and all(b["bounds"] for b in blocks):
        blocks.sort(key=lambda b: (round(b["bounds"][0] / 0.05), b["bounds"][1]))
    return [{"text": b["text"], **({"bounds": [round(v, 4) for v in b["bounds"]]} if b["bounds"] else {})}
            for b in blocks]


def is_minor(now, before):
    """True when a reading adds almost nothing to the window's last saved one: fewer than MINOR_CHANGE new
    characters, while keeping at least 80% of the text that was there (so a replaced page is never minor)."""
    total = sum(len(x) for x in now)
    kept = sum(len(x) for x in now if x in before)
    return total - kept < MINOR_CHANGE and kept >= 0.8 * total


def iso(moment=None):
    moment = moment or datetime.now(timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def normalize_app(value):
    name = str(value).strip().casefold()
    return name[:-4] if name.endswith(".exe") else name


def normalize_text(text):
    return " ".join(str(text).casefold().split())


def signature(app, text):
    return hashlib.sha256((app + "\n" + normalize_text(text)).encode()).hexdigest()


def bounded(low, high):
    def parse(value):
        number = int(value)
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(f"choose a value between {low} and {high}")
        return number

    return parse


# ---------------------------------------------------------------- platforms

class MacPlatform:
    """macOS through the ``window`` helper: one call reads the window in front.

    The helper reads the app's own text through Accessibility (what screen readers use) and falls
    back to recognizing text in a picture of that one window only when the app exposes almost no
    text and Screen Recording is allowed. Excluded apps and apps outside an ``--only`` list are
    never read. When macOS allows neither, the helper exits with a distinct code and ``sample``
    raises PermissionError, which ends the session so the recorder can say so at once.
    """

    name = "macos"
    method = "macos-accessibility"
    methods = {"accessibility": "macos-accessibility", "ocr": "macos-screencapturekit-vision"}
    max_backoff = 4

    def __init__(self, native=None):
        if native is None:
            from .mac_helpers import run

            native = lambda *args: run("window", *args)  # noqa: E731
        self.native = native

    def sample(self, allowed, excluded=frozenset()):
        args = ["read"]
        if ALL not in allowed:
            args += ["--only", ",".join(sorted(allowed))]
        if excluded:
            args += ["--exclude", ",".join(sorted(excluded))]
        frame = self.native(*args)
        if not frame:
            return NOT_FOCUSED
        if frame.get("skip"):
            return NOT_ALLOWLISTED
        lines = [{"text": x["text"], "bounds": x.get("bounds")}
                 for x in frame.get("lines", []) if str(x.get("text", "")).strip()]
        if not lines:
            return UNREADABLE
        return Reading(frame["app"], frame.get("title", ""), frame.get("capturedAt") or iso(),
                       "\n".join(x["text"] for x in lines), lines,
                       self.methods.get(frame.get("origin"), self.method), frame.get("url"))

    def apps(self):
        return [{"app": a["app"], "name": a.get("name") or a["app"]} for a in self.native("apps")]


def foreground_hwnd():
    """Exact HWND of the foreground window (0 if none). Windows only."""
    import ctypes
    from ctypes import wintypes as W

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = W.HWND
    return int(user32.GetForegroundWindow() or 0)


class WindowsPlatform:
    """Windows via windows_meeting's enumerate/PrintWindow/OCR helpers.

    The foreground HWND must be exactly the window being captured both before and after
    the image is taken. Other apps are never rendered. PrintWindow draws one window into
    a private bitmap (no screen DC); protected, minimized or GPU-only windows give no
    image or blank text and are skipped.
    """

    name = "windows"
    method = "windows-printwindow-ocr"
    max_backoff = 1  # focus checks are cheap; never delay catching a switch back

    def __init__(self, enumerate=None, foreground=None, grab=None, ocr=None, owns=None, now=None):
        from . import windows_meeting as wm

        self.list_windows = enumerate or wm.enumerate_windows
        self.foreground = foreground or foreground_hwnd
        self.grab = grab or wm.window_png
        self.ocr = ocr or wm.ocr_png
        self.owns = owns or wm.window_owned_by
        self.now = now or (lambda: datetime.now(timezone.utc))

    def sample(self, allowed, excluded=frozenset()):
        window = self.foreground()
        if not window:
            return NOT_FOCUSED
        info = next((w for w in self.list_windows() if w["window"] == window), None)
        if info is None or normalize_app(info["app"]) in excluded or (
                ALL not in allowed and normalize_app(info["app"]) not in allowed):
            return NOT_ALLOWLISTED
        if not self.owns(window, info["pid"]):
            return FOCUS_CHANGED
        if self.foreground() != window:  # exact HWND verification before capture
            return FOCUS_CHANGED
        acquired = self.now()
        png = self.grab(window)
        if self.foreground() != window or not self.owns(window, info["pid"]):  # discard if changed
            return FOCUS_CHANGED
        if not png:
            return UNAVAILABLE
        text = (self.ocr(png) or "").strip()[:MAX_TEXT]
        del png
        if not text:
            return UNREADABLE
        return Reading(info["app"], info["title"], iso(acquired), text, None, self.method)

    def apps(self):
        seen = OrderedDict()
        for w in self.list_windows():
            seen.setdefault(normalize_app(w["app"]), {"app": w["app"], "name": w["app"]})
        return list(seen.values())


def default_platform():
    if sys.platform == "darwin":
        return MacPlatform()
    if sys.platform == "win32":
        return WindowsPlatform()
    raise ValueError("cross-app screen memory requires macOS or Windows")


def available_apps(platform=None):
    """Open apps the person can choose from: [{"app", "name"}], sorted by name. Reads no window content."""
    platform = platform or default_platform()
    return sorted(platform.apps(), key=lambda a: a["name"].casefold())


# ---------------------------------------------------------------- session core

class ActivitySession:
    """One bounded capture session. ``run()`` blocks; everything else is thread-safe."""

    def __init__(self, store, apps, seconds=600, interval=10, platform=None,
                 clock=time.monotonic, sleep=None, now=None, exclude=(), exclude_sites=(), share=False):
        names = []
        self.share = share  # a bool, or a callable read at each reading (so a change applies at once)
        self.exclude = frozenset(normalize_app(a) for a in exclude if str(a).strip())
        self.exclude_sites = tuple(sorted({str(s).strip().lower().lstrip(".") for s in exclude_sites if str(s).strip()}))
        for app in apps if not isinstance(apps, str) else [apps]:
            name = normalize_app(app)
            if name and name not in names:
                names.append(name)
        if not names:
            raise ValueError("choose at least one application")
        if len(names) > MAX_APPS:
            raise ValueError(f"choose at most {MAX_APPS} applications")
        if not 1 <= seconds <= MAX_SECONDS:
            raise ValueError(f"choose a duration from 1 second to {MAX_SECONDS // 3600} hours")
        if not MIN_INTERVAL <= interval <= MAX_INTERVAL:
            raise ValueError(f"choose an interval from {MIN_INTERVAL} to {MAX_INTERVAL} seconds")
        self.store, self.apps = store, tuple(names)
        self.seconds, self.interval = seconds, interval
        self.platform = platform or default_platform()
        self.clock = clock
        self.session_id = uuid4().hex
        self._stop = threading.Event()
        self._sleep = sleep or (lambda s: self._stop.wait(s))
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._previous = None
        self._granted = None
        self._paused = False
        self._recent = OrderedDict()
        self._saved = OrderedDict()  # (app, title) -> paragraphs of that window's last saved reading
        self._status = {
            "state": "ready", "session": self.session_id, "apps": list(names),
            "platform": self.platform.name, "method": self.platform.method,
            "seconds": seconds, "interval": interval, "started_at": None, "ends_at": None,
            "polls": 0, "observations": 0, "duplicates": 0, "minor": 0, "deleted_skipped": 0,
            "skipped": {}, "last_observation_at": None, "last_app": None,
            "last_source": None, "last_error": None, "errors": 0,
        }

    # -- consent
    def scope_text(self):
        minutes = self.seconds / 60
        span = f"{self.seconds} seconds" if self.seconds < 120 else f"{minutes:g} minutes"
        if ALL in self.apps:
            skipped = ", ".join(sorted(self.exclude)) or "none"
            sites = ", ".join(self.exclude_sites) or "none"
            return (
                f"Taset will read on-screen text from whichever window is in front, about every "
                f"{self.interval} seconds, in every app except: {skipped}. Web pages on these sites "
                f"are skipped: {sites}, and so are sign-in, sign-up, password and payment pages on any site. "
                f"For web pages the address is saved with the text. Password fields are never read. " + SCOPE_FOOTER
            )
        return (
            f"Taset will read on-screen text from the focused window only while it belongs "
            f"to: {', '.join(self.apps)}. All other apps are skipped and never captured. "
            f"It checks about every {self.interval} seconds for up to {span}. " + SCOPE_FOOTER
        )

    def grant(self, shown):
        """Record consent. ``shown`` must be the exact scope text the user was shown."""
        if shown != self.scope_text():
            raise ValueError("consent must be given to the scope text exactly as shown")
        self._granted = shown

    # -- control / status
    def status(self):
        with self._lock:
            snap = dict(self._status)
            snap["skipped"] = dict(self._status["skipped"])
            snap["paused"] = self._paused
        return snap

    def pause(self):
        self._previous = None
        self._paused = True

    def resume(self):
        self._paused = False

    def stop(self):
        self._stop.set()

    def _set(self, **fields):
        with self._lock:
            self._status.update(fields)

    def _count(self, key, reason=None):
        with self._lock:
            if reason is None:
                self._status[key] += 1
            else:
                self._status[key][reason] = self._status[key].get(reason, 0) + 1

    def _capture_on(self):
        return self.store.setting("capture", "on") == "on"

    # -- loop
    def run(self):
        if self._granted is None:
            raise ValueError("start requires the user's explicit consent to the shown scope")
        if self._status["state"] != "ready":
            raise ValueError("this session already ran; create a new one")
        started = self.clock()
        deadline = started + self.seconds
        begun = self._now()
        self._set(state="running", started_at=iso(begun),
                  ends_at=iso(begun + timedelta(seconds=self.seconds)))
        final, idle, failures = "finished", 0, 0
        try:
            while True:
                if self._stop.is_set():
                    final = "stopped"
                    break
                remaining = deadline - self.clock()
                if remaining <= 0:
                    break
                if not self._capture_on():
                    final = "policy_paused"
                    break
                if self._paused:
                    self._set(state="paused")
                    self._sleep(min(1.0, remaining))
                    continue
                self._set(state="running")
                self._count("polls")
                try:
                    result = self.platform.sample(frozenset(self.apps), self.exclude)
                except PermissionError as error:  # macOS took the permission away: end now, say why
                    self._set(last_error=str(error)[-300:])
                    final = NO_PERMISSION
                    break
                except Exception as error:  # helper failed for this one reading: skip it
                    result = UNAVAILABLE
                    self._set(last_error=str(error)[-300:])
                if self._stop.is_set():
                    final = "stopped"
                    break
                if not self._capture_on():
                    final = "policy_paused"  # discard the reading unsaved
                    break
                if self._paused:
                    continue
                if self.clock() >= deadline:
                    break
                if isinstance(result, str):
                    self._previous = None
                    self._count("skipped", result)
                    idle = idle + 1 if result in IDLE_REASONS else 0
                else:
                    idle = 0
                    outcome = self._observe(result)
                    if outcome == "policy":
                        final = "policy_paused"
                        break
                    failures = failures + 1 if outcome == "error" else 0
                    if failures >= ERROR_LIMIT:
                        final = "error"
                        break
                    if self.status()["observations"] >= MAX_OBSERVATIONS:
                        final = "limit_reached"
                        break
                factor = min(getattr(self.platform, "max_backoff", 1), 1 + idle // 2)
                remaining = deadline - self.clock()
                if remaining > 0:
                    self._sleep(min(self.interval * factor, remaining))
        except KeyboardInterrupt:
            final = "stopped"
        self._set(state=final)
        return self.status()

    def _observe(self, reading):
        """Save one reading. Returns saved|duplicate|skipped|policy|error."""
        app = normalize_app(reading.app)
        if app in self.exclude or OWN_WINDOW in (reading.title or "") or OWN_TEXT in (reading.text or ""):
            self._count("skipped", NOT_ALLOWLISTED)
            return "skipped"
        url = page_address(reading)
        if site_excluded(url, self.exclude_sites) or sensitive_page(url) or sensitive_window(reading.title):
            self._count("skipped", EXCLUDED_SITE)
            return "skipped"
        text = reading.text[:MAX_TEXT]
        if len(normalize_text(text)) < MIN_TEXT:
            self._count("skipped", UNREADABLE)
            return "skipped"
        sig = signature(app + "\n" + reading.title[:200], text)
        if sig in self._recent:
            if self._previous and self._previous[0] != (app, reading.title[:200]):
                self._previous = None
            self._recent.move_to_end(sig)
            self._count("duplicates")
            return "duplicate"
        locator = f"{reading.captured_at} · {reading.app} · {reading.title[:200]}"
        base = {"captured_at": reading.captured_at, "application": reading.app,
                "window_title": reading.title[:200], "method": reading.method,
                "channel": "screen", "locator": locator}
        if url:
            base["url"] = url[:500]
            base["locator"] = f"{locator} · {site_of(url)}"
        if reading.lines:
            spans, remaining = [], MAX_TEXT
            for line in paragraphs(reading.lines)[:MAX_SPANS]:
                if remaining <= 0:
                    break
                value = line["text"][:remaining]
                spans.append({**base, "text": value, **({"bounds": line["bounds"]} if line.get("bounds") else {})})
                remaining -= len(value)
        else:
            spans = [{**base, "text": p["text"], "offset": p["offset"]}
                     for p in chunks(text, locator)][:MAX_SPANS]
        window = (app, reading.title[:200])
        paragraphs_now = [x["text"] for x in spans]
        before = self._saved.get(window)
        if before is not None and is_minor(paragraphs_now, before):
            # Same window, almost the same text (a ticking clock, a typing indicator): nothing new to keep.
            self._count("minor")
            return "duplicate"
        number = self.status()["observations"] + 1
        try:
            receipt = self.store.ingest(
                SOURCE_PREFIX + app_label(reading.app), spans,
                f"{IDENTITY_PREFIX}{self.session_id}:{number:05d}",
                bool(self.share() if callable(self.share) else self.share), "window")
        except ValueError as error:
            message = str(error)
            if "previously deleted" in message:
                self._remember(sig)  # the user erased it: never recreate
                self._count("deleted_skipped")
                return "skipped"
            if "paused" in message:
                return "policy"
            self._set(last_error=message[-300:])
            self._count("errors")
            return "error"
        except Exception as error:
            self._set(last_error=str(error)[-300:])
            self._count("errors")
            return "error"
        # Remember even if the user deletes this source later: no resurrection.
        self._remember(sig)
        self._saved[window] = frozenset(paragraphs_now)
        self._saved.move_to_end(window)
        while len(self._saved) > 200:
            self._saved.popitem(last=False)
        if self.store.setting("learning") == "on":
            from . import patterns
            label = (app, reading.title[:200])
            ref = f"{receipt['source']}.{receipt['revision']}.1"
            if self._previous:
                patterns.index_activity(self.store, self.session_id, self._previous, label,
                                        ref, reading.captured_at, self.interval)
            self._previous = (label, ref, reading.captured_at)
        else:
            self._previous = None
        self._count("observations")
        self._set(last_observation_at=reading.captured_at, last_app=reading.app,
                  last_source=receipt["source"])
        return "saved"

    def _remember(self, sig):
        self._recent[sig] = True
        while len(self._recent) > RECENT_SIGNATURES:
            self._recent.popitem(last=False)


# ---------------------------------------------------------------- stored observations

def observations(store, session=None):
    """Saved activity items: [{source, session, app, changed}] (newest first)."""
    found = []
    for row in store.db.execute("SELECT id, metadata, changed FROM source ORDER BY changed DESC"):
        try:
            meta = store.open(row["id"], row["metadata"])
        except Exception:
            continue
        identity = meta.get("identity", "")
        if meta.get("kind") != "window" or not identity.startswith(IDENTITY_PREFIX):
            continue
        owner = identity[len(IDENTITY_PREFIX):].split(":")[0]
        if session and owner != session:
            continue
        found.append({"source": row["id"], "session": owner,
                      "app": meta["name"][len(SOURCE_PREFIX):], "changed": row["changed"]})
    return found


def delete_session(store, session):
    """Erase every observation of one session (each stays erased; no resurrection)."""
    items = observations(store, session)
    for item in items:
        store.delete(item["source"])
    return {"session": session, "deleted": len(items)}


# ---------------------------------------------------------------- CLI

def register(sub):
    cmd = sub.add_parser("activity", help="user-started cross-app screen memory")
    ops = cmd.add_subparsers(dest="operation", required=True)
    ops.add_parser("apps", help="list open apps you can allowlist")
    start = ops.add_parser("start", help="capture the focused window of the chosen apps")
    start.add_argument("--app", action="append", required=True, dest="apps",
                       help="app to allow (bundle id on macOS, process name on Windows); repeatable")
    start.add_argument("--seconds", type=bounded(1, MAX_SECONDS), default=600)
    start.add_argument("--interval", type=bounded(MIN_INTERVAL, MAX_INTERVAL), default=10)
    ops.add_parser("list", help="list saved activity observations")
    ops.add_parser("status", help="whether continuous recording is running, and when it last saved")
    gone = ops.add_parser("delete", help="erase every observation of a session")
    gone.add_argument("session")


def dispatch(store, args, *, platform=None, ask=input, interactive=None, say=None):
    say = say or (lambda message: print(message, file=sys.stderr))
    if args.operation == "list":
        return observations(store)
    if args.operation == "status":
        from .agent import _recording
        return _recording(store)
    if args.operation == "delete":
        return delete_session(store, args.session)
    if store.setting("capture", "on") != "on":
        raise ValueError("workspace capture is paused")
    platform = platform or default_platform()
    choices = available_apps(platform)
    if args.operation == "apps":
        return choices
    open_apps = {normalize_app(x["app"]) for x in choices}
    missing = [a for a in args.apps if normalize_app(a) not in open_apps]
    if missing:
        raise ValueError(f"not open: {', '.join(missing)}. Run `activity apps` to see choices")
    session = ActivitySession(store, args.apps, args.seconds, args.interval, platform)
    tty = sys.stdin.isatty() if interactive is None else interactive
    if not tty:
        raise ValueError("starting screen memory requires an interactive terminal")
    shown = session.scope_text()
    say(shown + " Switch to the app after confirming. Type yes to begin.")
    if ask().strip().casefold() not in ("yes", "y"):
        return {"status": "cancelled", "observations": 0}
    session.grant(shown)
    result = session.run()
    return {"status": result["state"], **{k: result[k] for k in
            ("session", "observations", "duplicates", "skipped", "polls", "last_error")}}
