"""Cross-app screen memory. Fakes only: nothing here queries a real screen or window."""
import argparse
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from taset_neo import activity
from taset_neo.activity import ActivitySession, MacPlatform, Reading, WindowsPlatform
from taset_neo.store import Store


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


def reading(app="Notes", text="Atlas launch checklist", at="2026-11-25T12:00:00.000Z", title="t"):
    return Reading(app, title, at, text, None, "fake-method")


class FakePlatform:
    name, method, max_backoff = "fake", "fake-method", 1

    def __init__(self, script):
        self.script, self.calls = list(script), 0

    def sample(self, allowed, excluded=frozenset()):
        self.calls += 1
        self.seen = (allowed, excluded)
        item = self.script.pop(0) if self.script else activity.NOT_FOCUSED
        if callable(item):
            item = item()
        if isinstance(item, BaseException):
            raise item
        return item


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "home", "test")
        self.addCleanup(self.store.db.close)
        self.clock = Clock()

    def session(self, script, apps=("Notes",), seconds=100, interval=10, **kw):
        s = ActivitySession(self.store, apps, seconds, interval, FakePlatform(script),
                            clock=self.clock, sleep=self.clock.sleep,
                            now=lambda: datetime(2026, 11, 25, 12, tzinfo=timezone.utc), **kw)
        s.grant(s.scope_text())
        return s


class SessionCore(Base):
    def test_cross_app_repeats_suggest_only_after_three_days(self):
        from taset_neo import workflows
        self.store.setting_set("learning", "on")
        for day in (1, 2, 3):
            # recent days: a pattern last seen more than 45 days ago is withheld
            when = f"{datetime.now(timezone.utc) - timedelta(days=10 - day):%Y-%m-%d}T09:00:"
            first = reading(app="Desk", title="Inbox", text="Review incoming invoices", at=when + "00Z")
            second = reading(app="Ledger", title="Invoices", text="Invoice approval list", at=when + "10Z")
            session = self.session([first, second], apps=("Desk", "Ledger"), seconds=20)
            self.assertEqual(session.run()["observations"], 2)
            proposals = workflows.suggestions(self.store)
            self.assertEqual(len(proposals), 1 if day == 3 else 0)
        proposal = proposals[0]
        self.assertEqual(proposal["kind"], "repeated_app_sequence")
        self.assertEqual(len(proposal["observations"]), 3)
        self.store.delete(proposal["observations"][0]["citation"].split(".")[0])
        self.assertFalse(workflows.suggestions(self.store))

    def test_requires_exact_consent(self):
        s = ActivitySession(self.store, ["Notes"], 60, 10, FakePlatform([]),
                            clock=self.clock, sleep=self.clock.sleep)
        with self.assertRaises(ValueError):
            s.run()
        with self.assertRaises(ValueError):
            s.grant("sure")
        self.assertIn("notes", s.scope_text())
        self.assertIn("focused window only", s.scope_text())
        self.assertEqual("ready", s.status()["state"])

    def test_validation(self):
        for bad in (dict(apps=[]), dict(apps=["x"], seconds=0), dict(apps=["x"], interval=1),
                    dict(apps=["x"], seconds=activity.MAX_SECONDS + 1)):
            args = {"apps": ["x"], "seconds": 60, "interval": 10, **bad}
            with self.assertRaises(ValueError):
                ActivitySession(self.store, args["apps"], args["seconds"], args["interval"], FakePlatform([]))

    def test_saves_private_encrypted_with_original_time_and_dedups(self):
        s = self.session([
            reading(text="Atlas launch checklist", at="2026-11-25T12:00:01.000Z"),
            reading(text="  atlas   LAUNCH checklist "),  # same text: duplicate
            reading(text="Atlas budget approved", at="2026-11-25T12:00:21.000Z"),
            reading(text="Atlas launch checklist"),  # seen earlier: duplicate
        ])
        result = s.run()
        self.assertEqual("finished", result["state"])
        self.assertEqual(2, result["observations"])
        self.assertEqual(2, result["duplicates"])
        items = self.store.search("Atlas")["items"]
        self.assertEqual(2, len(items))
        self.assertFalse(self.store.search("Atlas", agent=True)["items"])
        first = next(i for i in items if "checklist" in i["text"])
        self.assertEqual("2026-11-25T12:00:01.000Z", first["captured_at"])
        self.assertEqual("Notes", first["application"])
        self.assertEqual("fake-method", first["method"])
        raw = b"".join(bytes(r[0]) for r in self.store.db.execute("SELECT body FROM span"))
        self.assertNotIn(b"Atlas", raw)
        self.assertEqual(2, len(activity.observations(self.store, s.session_id)))

    def test_other_apps_and_races_are_skipped_and_counted(self):
        s = self.session([activity.NOT_ALLOWLISTED, activity.FOCUS_CHANGED, activity.UNAVAILABLE,
                          activity.UNREADABLE, reading(text="ok")], seconds=60)
        r = s.run()
        self.assertEqual(0, r["observations"])  # "ok" is shorter than MIN_TEXT
        self.assertEqual({"not_allowlisted": 1, "focus_changed": 1, "unavailable": 1,
                          "unreadable": 2}, {k: v for k, v in r["skipped"].items() if k != "not_focused"})

    def test_platform_error_never_crashes_and_is_skipped(self):
        s = self.session([RuntimeError("Screen Recording access is off"), reading()], seconds=30)
        r = s.run()
        self.assertEqual("finished", r["state"])
        self.assertEqual(1, r["skipped"]["unavailable"])
        self.assertIn("Screen Recording", r["last_error"])
        self.assertEqual(1, r["observations"])

    def test_policy_stop_when_workspace_capture_paused(self):
        def pause():
            self.store.setting_set("capture", "off")
            return reading(text="Secret after pause")
        s = self.session([reading(text="Before pause text"), pause, reading(text="never saved")])
        r = s.run()
        self.assertEqual("policy_paused", r["state"])
        self.assertEqual(1, r["observations"])
        self.store.setting_set("capture", "on")
        self.assertFalse(self.store.search("never")["items"])
        self.assertFalse(self.store.search("Secret")["items"])

    def test_policy_paused_before_start_saves_nothing(self):
        self.store.setting_set("capture", "off")
        s = self.session([reading()])
        self.assertEqual("policy_paused", s.run()["state"])
        self.assertEqual(0, s.platform.calls)

    def test_deleted_observation_is_not_recreated_and_session_continues(self):
        s = self.session([reading(text="Atlas draft one"), reading(text="Atlas draft one"),
                          reading(text="Atlas draft two")])
        def erase(_):
            for item in activity.observations(self.store, s.session_id):
                self.store.delete(item["source"])
        original = s._observe
        calls = []
        def watch(r):
            out = original(r)
            if out == "saved" and not calls:
                calls.append(1)
                erase(None)
            return out
        s._observe = watch
        r = s.run()
        self.assertEqual("finished", r["state"])
        self.assertEqual(2, r["observations"])
        remaining = [i["text"] for i in self.store.search("Atlas")["items"]]
        self.assertEqual(["Atlas draft two"], remaining)
        self.assertEqual(1, r["duplicates"])

    def test_previously_deleted_identity_is_skipped(self):
        s = self.session([reading(text="Atlas draft")])
        ident = f"{activity.IDENTITY_PREFIX}{s.session_id}:00001"
        r0 = self.store.ingest("x", [{"text": "seed", "locator": "l"}], ident, False, "window")
        self.store.delete(r0["source"])
        r = s.run()
        self.assertEqual(1, r["deleted_skipped"])
        self.assertEqual(0, r["observations"])
        self.assertEqual("finished", r["state"])

    def test_delete_session_erases_everything(self):
        s = self.session([reading(text="Atlas one"), reading(text="Atlas two")])
        s.run()
        self.assertEqual(2, activity.delete_session(self.store, s.session_id)["deleted"])
        self.assertEqual([], activity.observations(self.store))
        self.assertFalse(self.store.search("Atlas")["items"])

    def test_ctrl_c_stops_cleanly(self):
        s = self.session([reading(text="Atlas one"), KeyboardInterrupt()])
        self.assertEqual("stopped", s.run()["state"])
        self.assertEqual(1, s.status()["observations"])

    def test_stop_and_soft_pause(self):
        s = self.session([reading(text="Atlas one"), reading(text="Atlas two")], seconds=100)
        s.pause()
        slept = []
        def sleeper(sec):
            slept.append(sec)
            self.clock.sleep(sec)
            if len(slept) == 3:
                s.stop()
        s._sleep = sleeper
        r = s.run()
        self.assertEqual("stopped", r["state"])
        self.assertEqual(0, s.platform.calls)
        self.assertEqual(0, r["observations"])

    def test_bounded_duration_and_polling(self):
        s = self.session([], seconds=100, interval=10)
        r = s.run()
        self.assertEqual("finished", r["state"])
        self.assertLessEqual(r["polls"], 10)
        self.assertLessEqual(self.clock.t, 100)

    def test_idle_backoff_only_when_platform_allows(self):
        s = self.session([], seconds=1000, interval=10)
        s.platform.max_backoff = 4
        r = s.run()
        fast = self.session([], seconds=1000, interval=10)
        self.clock.t = 0
        r2 = fast.run()
        self.assertLess(r["polls"], r2["polls"])

    def test_session_cannot_run_twice(self):
        s = self.session([])
        s.run()
        with self.assertRaises(ValueError):
            s.run()

    def test_ingest_failures_stop_after_limit(self):
        s = self.session([reading(text=f"Atlas {i}x") for i in range(10)], seconds=1000)
        def boom(*a, **k):
            raise ValueError("disk exploded")
        s.store = type("S", (), {"setting": self.store.setting, "ingest": staticmethod(boom)})()
        r = s.run()
        self.assertEqual("error", r["state"])
        self.assertEqual(activity.ERROR_LIMIT, r["errors"])


class Windows(unittest.TestCase):
    def build(self, foregrounds, window="chrome", png=b"png", text="Atlas page text"):
        self.log = []
        fg = list(foregrounds)
        info = [{"window": 7, "pid": 70, "app": window, "title": "Doc"},
                {"window": 8, "pid": 80, "app": "slack", "title": "Chat"}]
        def foreground():
            return fg.pop(0) if len(fg) > 1 else fg[0]
        def grab(hwnd):
            self.log.append(("grab", hwnd))
            return png
        def ocr(data):
            self.log.append(("ocr", data))
            return text
        return WindowsPlatform(enumerate=lambda: info, foreground=foreground, grab=grab, ocr=ocr,
                               owns=lambda w, p: True,
                               now=lambda: datetime(2026, 11, 25, 12, tzinfo=timezone.utc))

    def test_captures_verified_foreground_allowlisted_window(self):
        r = self.build([7, 7, 7]).sample({"chrome"})
        self.assertIsInstance(r, Reading)
        self.assertEqual(("chrome", "Doc", "Atlas page text"), (r.app, r.title, r.text))
        self.assertEqual("2026-11-25T12:00:00.000Z", r.captured_at)
        self.assertEqual("windows-printwindow-ocr", r.method)

    def test_other_app_is_never_captured(self):
        p = self.build([8])
        self.assertEqual(activity.NOT_ALLOWLISTED, p.sample({"chrome"}))
        self.assertEqual([], self.log)

    def test_unlisted_foreground_is_not_captured(self):
        p = self.build([99])
        self.assertEqual(activity.NOT_ALLOWLISTED, p.sample({"chrome"}))
        self.assertEqual([], self.log)

    def test_focus_race_before_and_after(self):
        before = self.build([7, 8])
        self.assertEqual(activity.FOCUS_CHANGED, before.sample({"chrome"}))
        self.assertEqual([], self.log)
        after = self.build([7, 7, 8])
        self.assertEqual(activity.FOCUS_CHANGED, after.sample({"chrome"}))
        self.assertEqual([("grab", 7)], self.log)  # image discarded unread, no OCR

    def test_minimized_or_protected_and_blank(self):
        self.assertEqual(activity.UNAVAILABLE, self.build([7], png=None).sample({"chrome"}))
        self.assertEqual(activity.UNREADABLE, self.build([7], text=" ").sample({"chrome"}))

    def test_no_foreground_and_exe_suffix(self):
        self.assertEqual(activity.NOT_FOCUSED, self.build([0]).sample({"chrome"}))
        self.assertEqual("chrome", activity.normalize_app("Chrome.EXE"))

    def test_session_with_windows_platform_saves_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "home", "test")
            clock = Clock()
            s = ActivitySession(store, ["chrome.exe"], 30, 10, self.build([7]), clock=clock,
                                sleep=clock.sleep)
            s.grant(s.scope_text())
            r = s.run()
            self.assertEqual(1, r["observations"])
            self.assertEqual(r["polls"] - 1, r["duplicates"])
            self.assertTrue(store.search("Atlas")["items"])
            store.db.close()


class Mac(unittest.TestCase):
    """The Mac platform asks the window helper for one reading of the window in front."""

    def build(self, answer):
        self.calls = []

        def native(*args):
            self.calls.append(args)
            if args == ("apps",):
                return [{"app": "com.apple.Safari", "name": "Safari"}, {"app": "com.apple.mail", "name": "Mail"}]
            if isinstance(answer, BaseException):
                raise answer
            return answer
        return MacPlatform(native)

    def frame(self, text="Atlas", origin="accessibility"):
        return {"app": "com.apple.Safari", "title": "B", "capturedAt": "2026-11-25T12:00:02Z", "origin": origin,
                "url": "https://example.com/a", "lines": [{"text": text, "bounds": [0, 0, 1, 1]}, {"text": " "}]}

    def test_reads_the_front_window_with_exclusions_and_allowlist(self):
        p = self.build(self.frame())
        r = p.sample({activity.ALL}, frozenset({"com.1password.1password", "dev.taset.neo"}))
        self.assertEqual(("com.apple.Safari", "B", "Atlas", "macos-accessibility", "https://example.com/a"),
                         (r.app, r.title, r.text, r.method, r.url))
        self.assertEqual(("read", "--exclude", "com.1password.1password,dev.taset.neo"), self.calls[-1])
        p.sample({"com.apple.safari", "com.apple.mail"})
        self.assertEqual(("read", "--only", "com.apple.mail,com.apple.safari"), self.calls[-1])

    def test_text_recognition_is_named_as_such(self):
        self.assertEqual("macos-screencapturekit-vision", self.build(self.frame(origin="ocr")).sample({activity.ALL}).method)

    def test_null_skip_and_blank(self):
        self.assertEqual(activity.NOT_FOCUSED, self.build(None).sample({activity.ALL}))
        self.assertEqual(activity.NOT_ALLOWLISTED, self.build({"skip": "excluded"}).sample({activity.ALL}))
        blank = {"app": "x", "title": "", "capturedAt": "t", "lines": [{"text": " "}]}
        self.assertEqual(activity.UNREADABLE, self.build(blank).sample({activity.ALL}))

    def test_available_apps_sorted_by_name(self):
        self.assertEqual(["Mail", "Safari"], [a["name"] for a in activity.available_apps(self.build(None))])

    def test_session_saves_paragraph_spans_with_bounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "home", "test")
            clock = Clock()
            s = ActivitySession(store, ["com.apple.Safari"], 30, 10, self.build(self.frame("Atlas roadmap")),
                                clock=clock, sleep=clock.sleep)
            s.grant(s.scope_text())
            self.assertEqual(1, s.run()["observations"])
            item = store.search("Atlas")["items"][0]
            self.assertEqual([0, 0, 1, 1], item["bounds"])
            self.assertEqual("macos-accessibility", item["method"])
            store.db.close()

    def test_search_returns_one_hit_per_reading(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "home", "test")
            clock = Clock()
            frame = self.frame()
            frame["lines"] = [{"text": "Atlas pricing overview", "bounds": [0.05, 0.1, 0.5, 0.02]},
                              {"text": "Atlas pricing details for March", "bounds": [0.05, 0.5, 0.5, 0.02]}]
            s = ActivitySession(store, activity.ALL, 30, 10, self.build(frame), clock=clock, sleep=clock.sleep)
            s.grant(s.scope_text())
            s.run()
            store.ingest("notes", [{"text": "Atlas pricing in the notes"}, {"text": "Atlas pricing again"}], "n", False)
            hits = store.search("Atlas pricing", 10)["items"]
            self.assertEqual(["text", "text", "window"], sorted(h["kind"] for h in hits))  # documents keep every paragraph
            store.db.close()

    def test_a_ticking_clock_is_not_a_new_reading_but_new_text_is(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "home", "test")
            clock = Clock()

            def frame(*paras, title="Plan"):
                return {"app": "com.apple.Notes", "title": title, "capturedAt": "2026-11-25T12:00:00Z",
                        "origin": "accessibility",
                        "lines": [{"text": t, "bounds": [0.05, 0.1 + 0.2 * i, 0.6, 0.02]} for i, t in enumerate(paras)]}
            body = "Ship the Atlas launch on March 12 after the legal review"
            answers = iter([frame(body, "12:01"), frame(body, "12:02"),            # clock tick: skipped
                            frame(body + " and pricing sign-off", "12:03"),        # edited paragraph: saved
                            frame(body, "12:04", title="Other plan")])             # another window: saved
            s = ActivitySession(store, activity.ALL, 40, 10, MacPlatform(lambda *a: next(answers)),
                                clock=clock, sleep=clock.sleep)
            s.grant(s.scope_text())
            r = s.run()
            self.assertEqual((3, 1), (r["observations"], r["minor"]))
            store.db.close()

    def test_lost_permission_ends_the_session_at_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "home", "test")
            clock = Clock()
            p = self.build(PermissionError("no_permission: allow Taset Neo under Accessibility"))
            s = ActivitySession(store, activity.ALL, 600, 10, p, clock=clock, sleep=clock.sleep)
            s.grant(s.scope_text())
            r = s.run()
            self.assertEqual((activity.NO_PERMISSION, 1, 0), (r["state"], r["polls"], r["observations"]))
            self.assertIn("Accessibility", r["last_error"])
            store.db.close()


class MacHelper(unittest.TestCase):
    """The helper's exit code for a refused permission becomes PermissionError."""

    def test_exit_codes(self):
        import subprocess
        from unittest import mock
        from taset_neo import mac_helpers

        def fake(code, out="null", err=""):
            return mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], code, out, err))
        with mock.patch.object(mac_helpers.sys, "platform", "darwin"), \
                mock.patch.object(mac_helpers, "command", return_value=["window"]):
            with fake(0, '{"skip": "excluded"}'):
                self.assertEqual({"skip": "excluded"}, mac_helpers.run("window", "read"))
            with fake(3, err="no_permission: allow Taset"), self.assertRaises(PermissionError):
                mac_helpers.run("window", "read")
            with fake(1, err="boom"), self.assertRaisesRegex(ValueError, "boom"):
                mac_helpers.run("window", "read")


class Paragraphs(unittest.TestCase):
    def test_wrapped_lines_join_and_columns_stay_apart(self):
        h = 0.02
        lines = [
            {"text": "Recents", "bounds": [0.02, 0.10, 0.15, h]},
            {"text": "I can't tell what you did in the last", "bounds": [0.30, 0.10, 0.6, h]},
            {"text": "Pitch deck", "bounds": [0.02, 0.14, 0.15, h]},
            {"text": "two minutes. Taset has nothing recor-", "bounds": [0.30, 0.125, 0.6, h]},
            {"text": "ded for that window.", "bounds": [0.30, 0.15, 0.4, h]},
            {"text": "A new message far below", "bounds": [0.30, 0.40, 0.5, h]},
            {"text": "no position"},
        ]
        got = [p["text"] for p in activity.paragraphs(lines)]
        self.assertEqual(["Recents", "I can't tell what you did in the last two minutes. Taset has nothing "
                          "recorded for that window.", "Pitch deck", "A new message far below", "no position"], got)
        placed = activity.paragraphs(lines[:-1])  # all positioned: column by column
        self.assertEqual(["Recents", "Pitch deck"], [p["text"] for p in placed[:2]])
        joined = placed[2]["bounds"]
        self.assertAlmostEqual(0.10, joined[1])
        self.assertAlmostEqual(0.07, joined[3], places=4)


class Cli(Base):
    def parse(self, *argv):
        parser = argparse.ArgumentParser()
        activity.register(parser.add_subparsers(dest="cmd", required=True))
        return parser.parse_args(["activity", *argv])

    def platform(self, script=()):
        p = FakePlatform(script)
        p.apps = lambda: [{"app": "Notes", "name": "Notes"}]
        return p

    def test_parser_bounds(self):
        a = self.parse("start", "--app", "Notes", "--app", "Mail", "--seconds", "60")
        self.assertEqual(["Notes", "Mail"], a.apps)
        for bad in (["start"], ["start", "--app", "x", "--interval", "1"],
                    ["start", "--app", "x", "--seconds", "0"]):
            with self.assertRaises(SystemExit):
                self.parse(*bad)

    def test_apps_and_list(self):
        r = activity.dispatch(self.store, self.parse("apps"), platform=self.platform())
        self.assertEqual("Notes", r[0]["app"])
        self.assertEqual([], activity.dispatch(self.store, self.parse("list")))

    def test_requires_interactive_yes_and_open_app(self):
        a = self.parse("start", "--app", "Notes", "--seconds", "30")
        said = []
        with self.assertRaises(ValueError):
            activity.dispatch(self.store, a, platform=self.platform(), interactive=False)
        r = activity.dispatch(self.store, a, platform=self.platform(), interactive=True,
                              ask=lambda: "no", say=said.append)
        self.assertEqual("cancelled", r["status"])
        self.assertIn("notes", said[0])  # scope shown before the question
        with self.assertRaises(ValueError):
            activity.dispatch(self.store, self.parse("start", "--app", "Ghost"),
                              platform=self.platform(), interactive=True, ask=lambda: "yes")

    def test_yes_runs_and_returns_structured_result(self):
        a = self.parse("start", "--app", "Notes", "--seconds", "5", "--interval", "5")
        plat = self.platform([reading(text="Atlas memo")])
        orig = activity.ActivitySession.__init__
        def patched(self_, store, apps, seconds, interval, platform=None, **kw):
            orig(self_, store, apps, seconds, interval, platform,
                 clock=self.clock, sleep=self.clock.sleep)
        activity.ActivitySession.__init__ = patched
        self.addCleanup(setattr, activity.ActivitySession, "__init__", orig)
        r = activity.dispatch(self.store, a, platform=plat, interactive=True,
                              ask=lambda: "YES", say=lambda m: None)
        self.assertEqual(("finished", 1), (r["status"], r["observations"]))
        self.assertEqual(1, len(activity.observations(self.store)))
        self.assertEqual(1, activity.dispatch(self.store, self.parse("delete", r["session"]))["deleted"])

    def test_paused_workspace_refuses_start(self):
        self.store.setting_set("capture", "off")
        with self.assertRaises(ValueError):
            activity.dispatch(self.store, self.parse("start", "--app", "Notes"), platform=self.platform())


if __name__ == "__main__":
    unittest.main()
