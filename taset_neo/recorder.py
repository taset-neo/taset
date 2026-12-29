"""Continuous screen memory: record whichever window is in front, all day, with exclusions.

The person turns it on once and agrees to the exact scope. After that it runs whenever the
Taset app is open, quietly, in back-to-back sessions of up to four hours. It never reads
keystrokes, the clipboard or password fields. Text typed into a document or a chat is saved
the way it appears on screen. Excluded apps are never captured. Pages on excluded sites are
read but discarded unsaved. Everything is private by default: nothing reaches an agent
until the person shares a source.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
import time
from datetime import datetime

from . import activity

DEFAULT_EXCLUDED_APPS = [
    "com.1password.1password", "com.agilebits.onepassword7", "com.bitwarden.desktop",
    "com.lastpass.lastpassmacdesktop", "com.dashlane.dashlanephonefinal", "com.apple.keychainaccess",
    "com.apple.passwords", "com.apple.systempreferences", "com.apple.loginwindow",
    "com.apple.screensaver.engine", "com.apple.securityagent", "dev.taset.neo",
    "1password", "bitwarden", "keepassxc",
]
DEFAULT_EXCLUDED_SITES = ["accounts.google.com", "login.microsoftonline.com", "appleid.apple.com"]
CHUNK_SECONDS = activity.MAX_SECONDS
DEFAULT_INTERVAL = 10
RETRY_SECONDS = 60
PERMISSION_POLL = 3  # seconds between checks while macOS has not allowed reading the screen
NO_PERMISSION = activity.NO_PERMISSION
PERMISSION_TEXT = ("macOS has not allowed Taset to read the screen (System Settings, Privacy & Security, "
                   "Accessibility, called Device Control and Data Access on newer macOS).")


def _list(store, name, default):
    raw = store.setting(name)
    if raw is None:
        return list(default)
    try:
        value = json.loads(raw)
        return [str(v) for v in value] if isinstance(value, list) else list(default)
    except ValueError:
        return list(default)


def settings(store):
    """Owner settings narrowed by the organization's policy (which the owner cannot widen)."""
    from . import governance
    rules = governance.recording_rules()
    own_apps = _list(store, "recording_excluded_apps", DEFAULT_EXCLUDED_APPS)
    own_sites = _list(store, "recording_excluded_sites", DEFAULT_EXCLUDED_SITES)
    return {
        "on": store.setting("recording", "off") == "on" and rules["allowed"],
        "allowed": rules["allowed"],
        "consented_at": store.setting("recording_consent"),
        "apps": sorted(set(own_apps) | set(rules["excluded_apps"])),
        "sites": sorted(set(own_sites) | {s.lower() for s in rules["excluded_sites"]}),
        "own_apps": own_apps, "own_sites": own_sites,
        "policy_apps": list(rules["excluded_apps"]), "policy_sites": list(rules["excluded_sites"]),
        "apps_only": list(rules["apps_only"]) if rules["apps_only"] else None,
        "interval": int(store.setting("recording_interval", DEFAULT_INTERVAL)),
        "share_allowed": rules["share_with_agents"],
        "share": store.setting("recording_share", "off") == "on" and rules["share_with_agents"],
    }


SHARE_TEXT = ("New recordings will be shared with agents. Claude Code, Codex and other agents connected to this "
              "workspace (in the app, a terminal or an editor) can then search and quote them, and what they read "
              "is sent to that agent's provider. That is everything recorded from now on in every app you have "
              "not excluded: window titles, the sites you visit and the words on screen, personal browsing "
              "included. For example, an agent could see “14:02 Chrome · cheap flights to Lisbon - Google "
              "Search”. Search words and ids after ? in a web address are left out. Every read is logged. Turn "
              "this off at any time; recordings made while it is off stay private.")


def share(store, on, consent=None):
    """Share new recordings with agents (needs the exact text the person agreed to)."""
    if on:
        if not settings(store)["share_allowed"]:
            raise ValueError("your organization's policy keeps recordings private")
        if consent != SHARE_TEXT:
            raise ValueError("sharing recordings needs agreement to the text exactly as shown")
    with store.tx():
        store.setting_set("recording_share", "on" if on else "off")
    return settings(store)


def recordings(store, shared=None):
    """Recorded (activity) sources: [{id, version, agent}]; ``shared`` filters by audience."""
    rows = []
    for s in store.sources():
        if str(s.get("name", "")).startswith(activity.SOURCE_PREFIX) and (shared is None or bool(s["agent"]) == shared):
            rows.append({"id": s["id"], "version": s["revision"], "agent": bool(s["agent"])})
    return rows


def share_past(store):
    """Share every private recording made so far. Returns how many were shared."""
    if not settings(store)["share"]:
        raise ValueError("turn on sharing recordings with agents first")
    done = 0
    for row in recordings(store, shared=False):
        try:
            store.revise(row["id"], row["version"], agent=True)
            done += 1
        except ValueError:  # changed or deleted meanwhile
            continue
    return done


def scope_text(store):
    cfg = settings(store)
    session = activity.ActivitySession(store, cfg["apps_only"] or activity.ALL, CHUNK_SECONDS, cfg["interval"],
                                       platform=_NoPlatform(), exclude=cfg["apps"], exclude_sites=cfg["sites"])
    return session.scope_text()


def configure(store, on=None, apps=None, sites=None, interval=None, consent=None):
    """Change continuous recording. Turning it on needs the exact scope text the person saw."""
    with store.tx():
        if apps is not None:
            store.setting_set("recording_excluded_apps", json.dumps(sorted({a.strip() for a in apps if a.strip()})))
        if sites is not None:
            clean = sorted({s.strip().lower().lstrip(".").removeprefix("https://").removeprefix("http://").split("/")[0]
                            for s in sites if s.strip()})
            store.setting_set("recording_excluded_sites", json.dumps(clean))
        if interval is not None:
            if not activity.MIN_INTERVAL <= int(interval) <= activity.MAX_INTERVAL:
                raise ValueError(f"choose an interval from {activity.MIN_INTERVAL} to {activity.MAX_INTERVAL} seconds")
            store.setting_set("recording_interval", str(int(interval)))
    if on is True:
        if not settings(store)["allowed"]:
            raise ValueError("your organization's policy does not allow recording on this device")
        if consent != scope_text(store):
            raise ValueError("turning on recording needs agreement to the scope exactly as shown")
        with store.tx():
            store.setting_set("recording", "on")
            store.setting_set("recording_consent", datetime.now().astimezone().isoformat(timespec="seconds"))
    elif on is False:
        with store.tx():
            store.setting_set("recording", "off")
    return settings(store)


class _NoPlatform:
    name, method = "none", "none"

    def sample(self, allowed, excluded=frozenset()):
        return activity.NOT_FOCUSED


STATUS_FILE = "recording-status.json"
STATUS_EVERY = 10  # seconds between status file writes
LOCK_FILE = "recorder.lock"
ELSEWHERE = "elsewhere"  # another Taset (the app, or a terminal) is already recording this workspace
ELSEWHERE_TEXT = "Another Taset on this Mac is already recording, so this one is not."
ACTIVE_STATES = ("recording", "paused", "starting", NO_PERMISSION)


def claim(directory):
    """Take the one recorder place for a workspace. An open file to keep, True if no lock file can be made, or None.

    Two recorders (the app and a terminal, or two terminals) would save every reading twice. The place is
    held for as long as the file stays open and is freed by itself if the program dies.
    """
    try:
        import fcntl
    except ImportError:
        fcntl = None
        import msvcrt
    try:
        handle = open(Path(directory) / LOCK_FILE, "a+")
    except OSError:
        return True  # a folder that cannot hold the file must not stop recording
    try:
        if fcntl:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        return None
    return handle


def running_elsewhere(directory, now=None):
    """Whether another Taset is recording this workspace now (holds the place, or reported seconds ago)."""
    held = claim(directory)
    if held is None:
        return True
    if held is not True:
        held.close()
    try:
        data = json.loads((Path(directory) / STATUS_FILE).read_text())
    except (OSError, ValueError):
        return False
    now = time.time() if now is None else now
    return (data.get("state") in ACTIVE_STATES and not data.get("ended")
            and now - data.get("updated_at", 0) < STATUS_EVERY * 2.5)


def read_status(directory, now=None):
    """The recorder's last published state, for the CLI and agents. None when Taset never recorded here.

    A state older than two minutes means the app is not running, so nothing is being recorded.
    """
    file = Path(directory) / STATUS_FILE
    try:
        data = json.loads(file.read_text())
    except (OSError, ValueError):
        return None
    now = time.time() if now is None else now
    if now - data.get("updated_at", 0) > 120 and data.get("state") not in ("off", "off by policy"):
        data["state"] = "not_running"
    for key in ("updated_at", "stopped_at", "last_at"):
        value = data.get(key)
        if isinstance(value, (int, float)):
            data[key] = datetime.fromtimestamp(value).astimezone().isoformat(timespec="seconds")
    return data


def last_recorded(store):
    """When the newest dated evidence was recorded (epoch seconds), or None."""
    row = store.db.execute("SELECT max(at) FROM event_time").fetchone()
    return row[0] if row and row[0] is not None else None


def screen_permitted():
    """Whether macOS lets this process read the screen (Accessibility or Screen Recording)."""
    import sys
    if sys.platform != "darwin":
        return True
    from . import mac_permissions
    granted = mac_permissions.status()
    return granted["accessibility"] or granted["screen"]


class Recorder:
    """Runs continuous recording on a background thread with its own store connection.

    Before each session, and every few seconds while it waits, it asks macOS whether Taset may read
    the screen. Without permission it records nothing, reports ``no_permission`` with the time the
    last reading was saved, and starts again by itself as soon as the person allows it.
    """

    def __init__(self, home, workspace, platform=None, store_factory=None, sleep=None, permitted=None):
        from .store import Store

        self.home, self.workspace = home, workspace
        self.platform = platform
        self.permitted = permitted or (lambda: True if platform is not None else screen_permitted())
        self.store_factory = store_factory or (lambda: Store(home, workspace))
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._sleep = sleep or (lambda s: self._wake.wait(s))
        self._session = None
        self._paused_until = None
        self._lock = threading.Lock()
        self._status = {"state": "starting", "saved": 0, "last_app": None, "last_at": None, "error": None,
                        "skipped": {}, "since": None}
        self.thread = None
        self.status_dir = Path(home).expanduser() / workspace
        self._published, self._published_state = 0.0, None
        self._place = None

    # -- control
    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self._stop.clear()
        self.thread = threading.Thread(target=self._loop, name="taset-recorder", daemon=True)
        self.thread.start()

    def stop(self, wait=5):
        self._stop.set()
        self._wake.set()
        if self._session:
            self._session.stop()
        if self.thread:
            self.thread.join(wait)
            snap = self.status()  # say at once that nothing is recording any more (a refusal stays a refusal)
            if snap.get("state") in ("recording", "paused", "starting"):
                snap["state"] = "not_running"
            self.publish(snap, final=True)

    def nudge(self):
        """Settings or permissions changed: end the current session so the next one uses them."""
        if self._session:
            self._session.stop()
        self._wake.set()

    def pause(self, minutes=None):
        self._paused_until = (time.time() + minutes * 60) if minutes else float("inf")
        if self._session:
            self._session.pause()
        self._set(state="paused")

    def resume(self):
        self._paused_until = None
        if self._session:
            self._session.resume()
        self._wake.set()

    @property
    def paused(self):
        return self._paused_until is not None and time.time() < self._paused_until

    def publish(self, snap, final=False):
        """Write the state (no screen content) next to the workspace, at most every few seconds."""
        changed = snap.get("state") != self._published_state
        if self.status_dir is None or (not final and not changed and time.time() - self._published < STATUS_EVERY):
            return
        self._published, self._published_state = time.time(), snap.get("state")
        from .chronology import instant
        last = snap.get("last_at")
        data = {"state": snap.get("state"), "saved_this_run": snap.get("saved", 0),
                "last_at": instant(last) if isinstance(last, str) else last, "stopped_at": snap.get("stopped_at"),
                "error": snap.get("error"), "updated_at": time.time()}
        if final:
            data["ended"] = True  # this recorder has stopped, whatever state it stopped in
        try:
            tmp = Path(self.status_dir) / (STATUS_FILE + ".tmp")
            tmp.write_text(json.dumps(data))
            tmp.replace(Path(self.status_dir) / STATUS_FILE)
        except OSError:
            pass

    def status(self):
        with self._lock:
            snap = dict(self._status)
            snap["skipped"] = dict(self._status["skipped"])
        if self._session:
            live = self._session.status()
            if snap["state"] == NO_PERMISSION and (live["observations"] or live["skipped"]):
                self._set(state="recording", error=None, stopped_at=None)  # reading works again
                snap.update(state="recording", error=None, stopped_at=None)
            snap["saved"] += live["observations"]
            snap["last_app"] = live["last_app"] or snap["last_app"]
            snap["last_at"] = live["last_observation_at"] or snap["last_at"]
            for k, v in live["skipped"].items():
                snap["skipped"][k] = snap["skipped"].get(k, 0) + v
            snap["error"] = live.get("last_error") or snap["error"]
        if self.paused:
            snap["state"] = "paused"
            snap["paused_until"] = None if self._paused_until == float("inf") else self._paused_until
        self.publish(snap)
        return snap

    def _set(self, **fields):
        with self._lock:
            self._status.update(fields)

    def _blocked(self, store, error=None):
        """No permission: say so (once per stop), remember when it happened, look again soon."""
        if self._status["state"] != NO_PERMISSION:
            from .chronology import instant
            last = self._status["last_at"]
            self._set(state=NO_PERMISSION, stopped_at=instant(last) if last else last_recorded(store),
                      error=error or PERMISSION_TEXT)
        self._sleep(PERMISSION_POLL)

    # -- loop
    def _loop(self):
        store = self.store_factory()
        try:
            while not self._stop.is_set():
                self._wake.clear()
                cfg = settings(store)
                if not cfg["on"]:
                    self._set(state="off" if cfg["allowed"] else "off by policy")
                    self._sleep(30)
                    continue
                if self.paused:
                    self._sleep(min(30, max(1, (self._paused_until - time.time()) if self._paused_until != float("inf") else 30)))
                    continue
                self._paused_until = None
                if not self.permitted():
                    self._blocked(store)
                    continue
                if self._place is None:
                    self._place = claim(self.status_dir)
                    if self._place is None:
                        self._set(state=ELSEWHERE, error=ELSEWHERE_TEXT)
                        self._sleep(15)
                        continue
                try:  # before each session (at start, then every few hours): drop what is past the kept period
                    from . import retention
                    retention.prune(store)
                except Exception:
                    pass
                session = activity.ActivitySession(
                    store, cfg["apps_only"] or activity.ALL, CHUNK_SECONDS, cfg["interval"],
                    platform=self.platform or activity.default_platform(),
                    exclude=cfg["apps"], exclude_sites=cfg["sites"], share=lambda: settings(store)["share"])
                session.grant(session.scope_text())  # covered by the stored agreement to continuous recording
                self._session = session
                if self._status["state"] != NO_PERMISSION:  # after a refusal, wait for a reading that works
                    self._set(state="recording", error=None, stopped_at=None)
                self._set(since=self._status["since"] or activity.iso())
                result = session.run()
                self._session = None
                with self._lock:
                    self._status["saved"] += result["observations"]
                    self._status["last_app"] = result["last_app"] or self._status["last_app"]
                    self._status["last_at"] = result["last_observation_at"] or self._status["last_at"]
                    for k, v in result["skipped"].items():
                        self._status["skipped"][k] = self._status["skipped"].get(k, 0) + v
                if result["state"] == activity.NO_PERMISSION:
                    self._blocked(store, result.get("last_error"))
                elif result["state"] == "error":
                    self._set(state="error", error=result.get("last_error"))
                    self._sleep(RETRY_SECONDS)
                elif result["state"] == "policy_paused":
                    self._set(state="imports paused")
                    self._sleep(30)
        finally:
            self._session = None
            if self._place not in (None, True):
                self._place.close()
            self._place = None
            store.db.close()
