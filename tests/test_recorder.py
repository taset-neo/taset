import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from taset_neo import activity, recorder
from taset_neo.activity import ActivitySession, Reading
from taset_neo.store import Store


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


class Script:
    name, method, max_backoff = "fake", "fake-method", 1

    def __init__(self, items):
        self.items, self.seen = list(items), []

    def sample(self, allowed, excluded=frozenset()):
        self.seen.append((allowed, excluded))
        item = self.items.pop(0) if self.items else activity.NOT_FOCUSED
        if isinstance(item, BaseException):
            raise item
        return item


def page(app="com.google.chrome", text="Quarterly plan draft with owners", url=None, title="Plan"):
    return Reading(app, title, "2026-11-26T10:00:00.000Z", text, None, "fake-method", url)


class Base(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.store = Store(Path(self.home), "w")
        self.addCleanup(self.store.db.close)

    def session(self, items, **kw):
        clock = Clock()
        platform = Script(items)
        s = ActivitySession(self.store, activity.ALL, 100, 10, platform, clock=clock, sleep=clock.sleep,
                            now=lambda: datetime(2026, 11, 26, 10, tzinfo=timezone.utc), **kw)
        s.grant(s.scope_text())
        return s, platform


class AllAppsTests(Base):
    def test_every_app_except_excluded(self):
        s, platform = self.session([page(), page(app="com.apple.keychainaccess", text="secret keychain item")],
                                   exclude=["com.apple.keychainaccess"])
        result = s.run()
        self.assertEqual(result["observations"], 1)
        self.assertEqual(platform.seen[0], (frozenset({activity.ALL}), frozenset({"com.apple.keychainaccess"})))
        self.assertEqual(result["skipped"].get(activity.NOT_ALLOWLISTED), 1)

    def test_page_address_is_saved_and_excluded_sites_are_not(self):
        s, _ = self.session([page(url="https://docs.example.com/plan?id=1"),
                             page(url="https://www.mybank.com/accounts", text="Balance 1,204.55 checking")],
                            exclude_sites=["mybank.com"])
        result = s.run()
        self.assertEqual(result["observations"], 1)
        self.assertEqual(result["skipped"].get(activity.EXCLUDED_SITE), 1)
        hit = self.store.search("Quarterly plan")["items"][0]
        ev = self.store.evidence(hit["citation"])
        self.assertIn("docs.example.com", ev["locator"])
        self.assertEqual(self.store.search("Balance checking")["items"], [])

    def test_sign_in_sign_up_and_payment_pages_are_never_saved_on_any_site(self):
        s, _ = self.session([page(url="https://signin.aws.amazon.com/oauth", text="Root user email address sign in"),
                             page(url="https://shop.example.com/checkout/pay", text="Card ending 4242 billing address"),
                             page(url="https://github.com/login", text="Username or email address for GitHub"),
                             page(url="https://docs.example.com/plan", text="Quarterly plan draft with owners")])
        result = s.run()
        self.assertEqual((1, 3), (result["observations"], result["skipped"].get(activity.EXCLUDED_SITE)))
        self.assertEqual([], self.store.search("Root user email address")["items"])
        self.assertEqual([], self.store.search("Card ending billing")["items"])
        self.assertIn("sign-in, sign-up, password and payment pages", s.scope_text())

    def test_a_loading_sign_in_page_is_caught_by_its_address_bar_or_title(self):
        loading = Reading("com.google.Chrome", "Amazon Web Services Sign In - Google Chrome",
                          "2026-11-26T10:00:00.000Z", "us-east-1.signin.aws.amazon.com/sessions?x=1\nRoot user sign in",
                          [{"text": "us-east-1.signin.aws.amazon.com/sessions?x=1"}, {"text": "Root user sign in"}],
                          "fake-method", None)
        titled = page(title="Log in to GitHub", text="Username or email address")
        ticket = page(title="Login loop bug #42 - Jira", text="Customers report a login loop after the SSO change")
        bar = Reading("com.google.Chrome", "Plan", "2026-11-26T10:00:00.000Z", "docs.example.com/plan\nQuarterly plan",
                      [{"text": "docs.example.com/plan"}, {"text": "Quarterly plan with owners and dates"}], "fake-method", None)
        s, _ = self.session([loading, titled, ticket, bar])
        result = s.run()
        self.assertEqual((2, 2), (result["observations"], result["skipped"].get(activity.EXCLUDED_SITE)))
        self.assertTrue(self.store.search("login loop SSO")["items"])  # a ticket about logins is work, not a sign-in
        hit = self.store.search("Quarterly plan owners")["items"][0]
        self.assertEqual("https://docs.example.com/plan", hit["url"])  # address taken from the address bar

    def test_scope_names_exclusions(self):
        s, _ = self.session([], exclude=["dev.taset.neo"], exclude_sites=["mybank.com"])
        text = s.scope_text()
        self.assertIn("whichever window is in front", text)
        self.assertIn("dev.taset.neo", text)
        self.assertIn("mybank.com", text)
        self.assertIn("No keystrokes or clipboard", text)

    def test_site_matching(self):
        self.assertTrue(activity.site_excluded("https://a.mybank.com/x", ["mybank.com"]))
        self.assertFalse(activity.site_excluded("https://notmybank.com/x", ["mybank.com"]))
        self.assertFalse(activity.site_excluded(None, ["mybank.com"]))


class SettingsTests(Base):
    def test_defaults_and_consent(self):
        cfg = recorder.settings(self.store)
        self.assertFalse(cfg["on"])
        self.assertIn("com.apple.keychainaccess", cfg["apps"])
        self.assertIn("dev.taset.neo", cfg["apps"])
        with self.assertRaises(ValueError):
            recorder.configure(self.store, on=True, consent="something else")
        recorder.configure(self.store, sites=["https://www.MyBank.com/login", "intranet.acme.test"])
        shown = recorder.scope_text(self.store)
        self.assertIn("www.mybank.com", shown)
        cfg = recorder.configure(self.store, on=True, consent=shown)
        self.assertTrue(cfg["on"] and cfg["consented_at"])
        self.assertFalse(recorder.configure(self.store, on=False)["on"])

    def test_interval_bounds(self):
        with self.assertRaises(ValueError):
            recorder.configure(self.store, interval=1)


class PolicyTests(Base):
    def policy(self, body):
        import json, os
        from taset_neo import governance
        path = Path(self.home) / "policy.json"
        path.write_text(json.dumps(body))
        old = os.environ.get("TASET_POLICY")
        os.environ["TASET_POLICY"] = str(path)
        governance._cache.clear()

        def restore():
            if old is None:
                os.environ.pop("TASET_POLICY", None)
            else:
                os.environ["TASET_POLICY"] = old
            governance._cache.clear()
        self.addCleanup(restore)

    def test_policy_can_forbid_recording(self):
        recorder.configure(self.store, on=True, consent=recorder.scope_text(self.store))
        self.policy({"recording": {"allowed": False}})
        self.assertFalse(recorder.settings(self.store)["on"])
        with self.assertRaises(ValueError):
            recorder.configure(self.store, on=True, consent=recorder.scope_text(self.store))

    def test_policy_exclusions_cannot_be_removed(self):
        self.policy({"recording": {"excluded_apps": ["com.workday.app"], "excluded_sites": ["payroll.acme.test"],
                                   "apps_only": ["com.zendesk.desktop", "com.google.chrome"]}})
        recorder.configure(self.store, apps=[], sites=[])
        cfg = recorder.settings(self.store)
        self.assertIn("com.workday.app", cfg["apps"])
        self.assertIn("payroll.acme.test", cfg["sites"])
        self.assertEqual(cfg["apps_only"], ["com.zendesk.desktop", "com.google.chrome"])
        self.assertIn("only while it belongs to", recorder.scope_text(self.store))

    def test_policy_validation_and_chat_tools(self):
        from taset_neo import governance
        with self.assertRaises(ValueError):
            governance._check({"recording": {"apps_only": []}})
        with self.assertRaises(ValueError):
            governance._check({"recording": {"secret": 1}})
        self.policy({"agents": {"chat_tools": False, "clients": ["claude"]}})
        self.assertFalse(governance.chat_tools_allowed())
        governance.require_client("claude")
        with self.assertRaises(Exception):
            governance.require_client("gemini")


class RecorderTests(Base):
    def test_runs_continuously_and_stops(self):
        recorder.configure(self.store, on=True, consent=recorder.scope_text(self.store))
        recorder.configure(self.store, interval=5)
        items = [page(text=f"Working on item number {i} for the launch") for i in range(3)]
        platform = Script(items)
        rec = recorder.Recorder(self.home, "w", platform=platform,
                                store_factory=lambda: Store(Path(self.home), "w"))
        rec.start()
        deadline = time.time() + 30
        while time.time() < deadline and rec.status()["saved"] < 3:
            time.sleep(0.05)
        status = rec.status()
        self.assertEqual(status["state"], "recording")
        self.assertGreaterEqual(status["saved"], 3)
        rec.pause()
        self.assertEqual(rec.status()["state"], "paused")
        rec.stop()
        self.assertFalse(rec.thread.is_alive())

    def wait_for(self, rec, state, seconds=20):
        deadline = time.time() + seconds
        while time.time() < deadline and rec.status()["state"] != state:
            time.sleep(0.02)
        return rec.status()

    def test_without_permission_nothing_is_read_and_it_resumes_when_allowed(self):
        recorder.configure(self.store, on=True, consent=recorder.scope_text(self.store))
        allowed = {"now": False}
        platform = Script([page(text="Back to work on the launch plan")])
        rec = recorder.Recorder(self.home, "w", platform=platform, permitted=lambda: allowed["now"],
                                store_factory=lambda: Store(Path(self.home), "w"), sleep=lambda s: time.sleep(0.01))
        rec.start()
        status = self.wait_for(rec, "no_permission")
        self.assertEqual("no_permission", status["state"])
        self.assertIsNone(status["stopped_at"])  # nothing was ever recorded here
        self.assertEqual([], platform.seen)
        allowed["now"] = True
        deadline = time.time() + 10
        while time.time() < deadline and rec.status()["saved"] < 1:
            time.sleep(0.02)
        self.assertEqual(("recording", 1), (rec.status()["state"], rec.status()["saved"]))
        rec.stop()

    def test_permission_lost_mid_session_is_reported_with_the_last_reading(self):
        recorder.configure(self.store, on=True, consent=recorder.scope_text(self.store))
        recorder.configure(self.store, interval=5)
        platform = Script([page(text="Reviewing the hiring plan"), *[PermissionError("no_permission: allow Taset")] * 50])
        rec = recorder.Recorder(self.home, "w", platform=platform,
                                store_factory=lambda: Store(Path(self.home), "w"), sleep=lambda s: time.sleep(0.01))
        rec.start()
        status = self.wait_for(rec, "no_permission")
        rec.stop()
        self.assertEqual("no_permission", status["state"])
        self.assertEqual(1, status["saved"])
        self.assertAlmostEqual(datetime(2026, 11, 26, 10, tzinfo=timezone.utc).timestamp(), status["stopped_at"])
        self.assertIn("Taset", status["error"])

    def test_state_is_published_for_the_cli_and_agents(self):
        from taset_neo.agent import _recording
        recorder.configure(self.store, on=True, consent=recorder.scope_text(self.store))
        rec = recorder.Recorder(self.home, "w", platform=Script([]), permitted=lambda: False,
                                store_factory=lambda: Store(Path(self.home), "w"), sleep=lambda s: time.sleep(0.01))
        self.assertEqual("unknown", _recording(self.store)["state"])
        rec.start()
        self.wait_for(rec, "no_permission")
        rec.stop()
        status = _recording(self.store)
        self.assertEqual("no_permission", status["state"])
        self.assertIn("macOS", status["note"])
        stale = recorder.read_status(Path(self.home) / "w", now=time.time() + 600)
        self.assertEqual("not_running", stale["state"])  # the app stopped publishing: it is not running
        recorder.configure(self.store, on=False)
        self.assertEqual("off", _recording(self.store)["state"])

    def test_two_recorders_never_run_together(self):
        store = self.store
        recorder.configure(store, on=True, consent=recorder.scope_text(store))
        first = recorder.Recorder(self.home, "w", platform=Script([]), store_factory=lambda: Store(Path(self.home), "w"))
        second = recorder.Recorder(self.home, "w", platform=Script([]), sleep=lambda s: time.sleep(0.01),
                                   store_factory=lambda: Store(Path(self.home), "w"))
        first.start()
        deadline = time.time() + 10
        while time.time() < deadline and first.status()["state"] != "recording":
            time.sleep(0.02)
        second.start()
        while time.time() < deadline and second.status()["state"] != recorder.ELSEWHERE:
            time.sleep(0.02)
        self.assertEqual(recorder.ELSEWHERE, second.status()["state"])
        first.stop()
        while time.time() < deadline and second.status()["state"] != "recording":
            time.sleep(0.02)
        self.assertEqual("recording", second.status()["state"])  # it takes over when the first one leaves
        second.stop()

    def test_stopping_says_at_once_that_nothing_records_and_frees_the_place(self):
        recorder.configure(self.store, on=True, consent=recorder.scope_text(self.store))
        rec = recorder.Recorder(self.home, "w", platform=Script([]), store_factory=lambda: Store(Path(self.home), "w"))
        rec.start()
        self.wait_for(rec, "recording")
        folder = Path(self.home) / "w"
        self.assertTrue(recorder.running_elsewhere(folder))
        rec.stop()
        self.assertEqual("not_running", recorder.read_status(folder)["state"])
        self.assertFalse(recorder.running_elsewhere(folder))

    def test_its_own_terminal_window_is_never_recorded(self):
        own = page(text="Taset answered: the client asked for a discount", title=f"{activity.OWN_WINDOW} recording",
                   app="com.apple.terminal")
        session = ActivitySession(self.store, activity.ALL, 3, 5, platform=Script([own]), sleep=lambda s: None,
                                  clock=iter(range(100)).__next__)
        session.grant(session.scope_text())
        self.assertEqual(0, session.run()["observations"])

    def test_off_means_nothing_runs(self):
        platform = Script([page()])
        rec = recorder.Recorder(self.home, "w", platform=platform,
                                store_factory=lambda: Store(Path(self.home), "w"), sleep=lambda s: time.sleep(0.01))
        rec.start()
        time.sleep(0.2)
        rec.stop()
        self.assertEqual(platform.seen, [])
        self.assertEqual(rec.status()["state"], "off")


if __name__ == "__main__":
    unittest.main()


class ShareTests(PolicyTests):
    def test_recordings_stay_private_until_shared_and_sharing_applies_at_once(self):
        state = {"on": False}
        s, _ = self.session([page(text="Atlas pricing draft one"), page(text="Atlas pricing draft two")],
                            share=lambda: state["on"])
        platform_items = s.platform.items
        s.platform.items = platform_items[:1]
        s.run()
        self.assertEqual([], self.store.search("Atlas pricing", agent=True)["items"])
        with self.assertRaises(ValueError):
            recorder.share(self.store, True, consent="ok")
        with self.assertRaises(ValueError):
            recorder.share_past(self.store)
        recorder.share(self.store, True, consent=recorder.SHARE_TEXT)
        self.assertTrue(recorder.settings(self.store)["share"])
        state["on"] = True
        s2, _ = self.session([page(text="Atlas pricing draft two")], share=lambda: state["on"])
        s2.run()
        agent = [i["text"] for i in self.store.search("Atlas pricing", agent=True)["items"]]
        self.assertEqual(["Atlas pricing draft two"], agent)
        self.assertEqual(1, recorder.share_past(self.store))
        self.assertEqual(2, len(self.store.search("Atlas pricing", agent=True)["items"]))
        self.assertEqual([], recorder.recordings(self.store, shared=False))

    def test_policy_can_keep_recordings_private(self):
        self.policy({"recording": {"share_with_agents": False}})
        with self.assertRaises(ValueError):
            recorder.share(self.store, True, consent=recorder.SHARE_TEXT)
        self.assertFalse(recorder.settings(self.store)["share"])
