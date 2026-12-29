import io
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from taset_neo import activity, cli, console, mac_helpers, recorder
from taset_neo.activity import Reading
from taset_neo.store import Store


class Typed:
    """A person at the keyboard: answers in order, then closes the window."""

    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def __call__(self, prompt=""):
        self.prompts.append(prompt)
        if not self.answers:
            raise EOFError
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        if callable(answer):
            answer = answer()
        return answer


class Windows:
    name, method, max_backoff = "fake", "fake-method", 1

    def __init__(self, items):
        self.items, self.seen = list(items), 0

    def sample(self, allowed, excluded=frozenset()):
        self.seen += 1
        return self.items.pop(0) if self.items else activity.NOT_FOCUSED

    def apps(self):
        return [{"app": "com.google.chrome", "name": "Chrome"}]


def page(text, title="Pricing plan - Google Docs", app="com.google.chrome"):
    return Reading(app, title, activity.iso(), text, None, "fake-method", None)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = str(Path(self.tmp.name) / "home")
        self.out = io.StringIO()

    def ui(self, *answers, tty=True):
        self.typed = Typed(*answers)
        return console.Screen(ask=self.typed, out=self.out, tty=tty, width=200)

    def text(self):
        return self.out.getvalue()

    def store(self):
        store = Store(self.home, "personal")
        self.addCleanup(store.db.close)
        return store

    def options(self, platform=None, allowed=True, agents=()):
        return {"platform": platform or Windows([]), "permitted": lambda: allowed,
                "prepare": lambda: {"ready": True, "compiled": True, "error": None},
                "find": lambda client: client in agents,
                "register": lambda client, home, workspace, cwd=None: {"name": "taset-neo-x", "status": "registered"}}


class FirstRunTests(Base):
    def test_it_explains_asks_and_records_only_after_a_yes(self):
        code = console.run(self.home, "personal", self.ui("y"), **self.options())
        self.assertEqual(0, code)
        text = self.text()
        for words in ("no video and no screenshots", "keystrokes", "taset reset",
                      "whichever window is in front", "Keep this window open", "Recording stopped"):
            self.assertIn(words, text)
        self.assertIn("Turn recording on?", self.typed.prompts[0])
        store = self.store()
        cfg = recorder.settings(store)
        self.assertTrue(cfg["on"])
        self.assertIsNotNone(cfg["consented_at"])
        self.assertFalse(cfg["share"])
        self.assertIsNotNone(store.setting(console.SETUP_DONE))

    def test_no_means_nothing_is_recorded_and_it_is_not_asked_again(self):
        platform = Windows([page("The client asked for a discount on the annual plan")])
        console.run(self.home, "personal", self.ui("n"), **self.options(platform))
        self.assertIn("Recording stays off", self.text())
        self.assertFalse(recorder.settings(self.store())["on"])
        self.assertEqual(0, platform.seen)
        self.out.truncate(0)
        console.run(self.home, "personal", self.ui(), **self.options(platform))
        self.assertEqual(1, len(self.typed.prompts))  # only the prompt: no first-run question
        self.assertIn("Recording is off", self.text())

    def test_leaving_in_the_middle_of_setup_records_nothing_and_asks_again(self):
        code = console.run(self.home, "personal", self.ui(KeyboardInterrupt()), **self.options())
        self.assertEqual(1, code)
        store = self.store()
        self.assertFalse(recorder.settings(store)["on"])
        self.assertIsNone(store.setting(console.SETUP_DONE))

    def test_permission_steps_name_the_terminal_and_wait_for_the_switch(self):
        state = {"allowed": False, "asked": 0, "opened": []}

        def request():
            state["asked"] += 1

        def wait(seconds):
            state["allowed"] = True  # the person flips the switch while the window waits

        with mock.patch.dict(os.environ, {"TERM_PROGRAM": "Apple_Terminal"}):
            ok = console.permission_step(self.ui(""), check=lambda: state["allowed"], request=request,
                                         open_pane=state["opened"].append, wait=wait)
        self.assertTrue(ok)
        self.assertEqual(1, state["asked"])
        self.assertEqual(1, len(state["opened"]))
        text = self.text()
        self.assertIn("Turn on the switch next to Terminal", text)
        self.assertIn("every program you run from Terminal", text)
        self.assertIn("Allowed", text)

    def test_the_app_to_switch_on_is_named_for_common_terminals_and_never_guessed_wrong(self):
        from taset_neo import mac_permissions
        cases = [({"TERM_PROGRAM": "Apple_Terminal"}, "Terminal"), ({"TERM_PROGRAM": "iTerm.app"}, "iTerm"),
                 ({"TERM_PROGRAM": "WarpTerminal"}, "Warp"), ({"TERM_PROGRAM": "ghostty"}, "Ghostty"),
                 ({"TERM": "xterm-kitty"}, "kitty"), ({"TERM_PROGRAM": "vscode"}, "your editor (VS Code, Cursor, …)"),
                 ({"TERM_PROGRAM": "iTerm.app", "TMUX": "/tmp/tmux"}, "the terminal app you opened this in"),
                 ({}, "your terminal app")]
        with mock.patch.object(mac_permissions, "app_bundle", lambda: None):
            for env, name in cases:
                with mock.patch.dict(os.environ, env, clear=True):
                    self.assertEqual(name, mac_permissions.holder_name(), env)

    def test_permission_can_be_left_for_later_without_opening_anything(self):
        opened = []
        ok = console.permission_step(self.ui(KeyboardInterrupt()), check=lambda: False, request=lambda: opened.append(1),
                                     open_pane=opened.append, wait=lambda s: None)
        self.assertFalse(ok)
        self.assertEqual([], opened)
        self.assertIn("starts by itself", self.text())

    def test_a_mac_without_apples_tools_is_told_the_one_command(self):
        options = self.options()
        options["prepare"] = lambda: {"ready": False, "compiled": False, "error": mac_helpers.TOOLS_TEXT}
        with mock.patch.object(console.sys, "platform", "darwin"):
            console.run(self.home, "personal", self.ui("y"), **options)
        self.assertIn("xcode-select --install", self.text())
        self.assertFalse(recorder.settings(self.store())["on"])

    def test_agents_are_offered_and_sharing_needs_its_own_yes(self):
        console.run(self.home, "personal", self.ui("y", "y", "n"), **self.options(agents=("claude",)))
        text = self.text()
        self.assertIn("Connect Claude Code?", self.typed.prompts[1])
        self.assertIn("Share new recordings with agents?", self.typed.prompts[2])
        self.assertIn("registered", text)
        self.assertIn("sent to that agent's provider", text)
        self.assertIn("Recordings stay private", text)
        self.assertFalse(recorder.settings(self.store())["share"])


class WindowTests(Base):
    def wait_saved(self, count=1):
        def until():
            deadline = time.time() + 20
            store = Store(self.home, "personal")
            try:
                while time.time() < deadline and len(store.sources()) < count:
                    time.sleep(0.05)
            finally:
                store.db.close()
            return ""
        return until

    def test_it_records_while_open_and_answers_from_what_it_saw(self):
        platform = Windows([page("The client asked for a pricing discount of ten percent on the annual plan")])
        ui = self.ui("y", self.wait_saved(), "pricing discount", "/status", "/today", "/quit")
        console.run(self.home, "personal", ui, **self.options(platform))
        text = self.text()
        self.assertIn("pricing discount of ten percent", text)
        self.assertIn("Chrome · Pricing plan - Google Docs", text)
        self.assertRegex(text, r"\[[0-9a-f]{32}\.1\.1\]")
        self.assertIn("● Recording", text)
        self.assertIn("Memory: 1 item, 0 shared with agents", text)
        self.assertIn("Today: 1 readings", text)
        self.assertIn("Recording stopped (1 saved in this window)", text)
        status = recorder.read_status(Path(self.home) / "personal")
        self.assertEqual("not_running", status["state"])  # agents learn at once that nothing records now
        self.assertFalse(recorder.running_elsewhere(Path(self.home) / "personal"))

    def test_its_own_window_is_never_recorded(self):
        store = self.store()
        own = page("Taset answered: the client asked for a discount", title=f"{console.TITLE} recording", app="com.apple.terminal")
        session = activity.ActivitySession(store, activity.ALL, 3, 5, platform=Windows([own]), sleep=lambda s: None,
                                           clock=iter(range(100)).__next__)
        session.grant(session.scope_text())
        self.assertEqual(0, session.run()["observations"])
        inside = page(f"zsh  ● Recording · 3 saved\n{activity.OWN_TEXT}\n› what did the client say", title="main.py — project",
                      app="com.microsoft.vscode")  # an editor's terminal keeps the editor's own title
        session = activity.ActivitySession(store, activity.ALL, 3, 5, platform=Windows([inside]), sleep=lambda s: None,
                                           clock=iter(range(100)).__next__)
        session.grant(session.scope_text())
        self.assertEqual(0, session.run()["observations"])
        self.assertEqual([], store.sources())

    def test_commands_change_settings_and_mistakes_do_not_end_the_window(self):
        ui = self.ui("n", "/record on", "y", "/exclude site mybank.com", "/exclude", "/include site mybank.com",
                     "/include site nothere.com", "/nonsense", "/note call the accountant on Monday", "accountant",
                     "/pause 5", "/record off", "/help")
        console.run(self.home, "personal", ui, **self.options())
        text = self.text()
        self.assertIn("mybank.com is now excluded", text)
        self.assertIn("mybank.com is recorded again", text)
        self.assertIn("nothere.com is not in the list", text)
        self.assertIn("There is no /nonsense", text)
        self.assertIn("call the accountant on Monday", text)
        self.assertIn("Paused", text)
        self.assertIn("/reset", text)
        store = self.store()
        cfg = recorder.settings(store)
        self.assertFalse(cfg["on"])
        self.assertNotIn("mybank.com", cfg["sites"])

    def test_a_second_recorder_does_not_start_while_one_runs(self):
        store = self.store()
        recorder.configure(store, on=True, consent=recorder.scope_text(store))
        with store.tx():
            store.setting_set(console.SETUP_DONE, "x")
        held = recorder.claim(store.directory)
        self.addCleanup(held.close)
        platform = Windows([page("Something on screen that must not be saved twice")])
        console.run(self.home, "personal", self.ui("/status"), **self.options(platform))
        self.assertIn("Another Taset on this Mac is already recording", self.text())
        self.assertEqual(0, platform.seen)
        self.assertEqual(2, console.record(self.home, "personal", self.ui(tty=False), platform=platform))

    def test_record_alone_needs_the_agreement_first_then_runs(self):
        self.assertEqual(2, console.record(self.home, "personal", self.ui(tty=False), platform=Windows([])))
        self.assertIn("Run taset once", self.text())
        store = self.store()
        recorder.configure(store, on=True, consent=recorder.scope_text(store))
        platform = Windows([page("Reviewing the hiring plan with the team leads")])
        code = console.record(self.home, "personal", self.ui(tty=False), platform=platform, permitted=lambda: True,
                              tick=0.3, rounds=8)
        self.assertEqual(0, code)
        self.assertIn("Recording stopped (1 saved)", self.text())


class ResetTests(Base):
    def remembered(self):
        store = Store(self.home, "personal")
        store.ingest("Note", [{"text": "Something worth keeping for a while", "locator": "line 1", "channel": "note"}],
                     "n1", False, "note")
        store.db.close()
        program = Path(self.home) / "cli"
        program.mkdir()
        (program / "taset").write_text("the program")
        (Path(self.home) / "agents.json").write_text("{}")

    def test_one_command_erases_everything_but_the_program_after_the_word_is_typed(self):
        self.remembered()
        self.assertEqual(1, console.reset(self.home, self.ui("yes")))
        self.assertTrue((Path(self.home) / "personal" / "memory.db").exists())
        self.assertIn("Nothing was removed", self.text())
        self.assertEqual(0, console.reset(self.home, self.ui("reset")))
        self.assertEqual(["cli"], sorted(p.name for p in Path(self.home).iterdir()))
        self.assertIn("cannot be undone", " ".join(self.text().split()))
        self.assertIn("fresh start", self.text())
        self.assertEqual(0, console.reset(self.home, self.ui()))
        self.assertIn("Nothing to reset", self.text())

    def test_without_a_keyboard_it_needs_yes(self):
        self.remembered()
        self.assertEqual(2, console.reset(self.home, self.ui(tty=False)))
        self.assertTrue((Path(self.home) / "personal" / "memory.db").exists())
        self.assertEqual(0, console.reset(self.home, self.ui(tty=False), yes=True))
        self.assertFalse((Path(self.home) / "personal").exists())

    def test_it_refuses_a_folder_that_is_not_taset_memory(self):
        other = Path(self.tmp.name) / "documents"
        other.mkdir()
        (other / "thesis.txt").write_text("years of work")
        self.assertEqual(2, console.reset(str(other), self.ui("reset"), yes=True))
        self.assertTrue((other / "thesis.txt").exists())

    def test_it_refuses_while_taset_is_recording(self):
        self.remembered()
        held = recorder.claim(Path(self.home) / "personal")
        try:
            self.assertEqual(2, console.reset(self.home, self.ui("reset"), yes=True))
            self.assertTrue((Path(self.home) / "personal" / "memory.db").exists())
            self.assertIn("Quit it first", self.text())
        finally:
            held.close()

    def test_reset_from_inside_the_window_stops_recording_and_leaves(self):
        ui = self.ui("y", "/reset", "reset", "this is never read")
        console.run(self.home, "personal", ui, **self.options())
        self.assertFalse((Path(self.home) / "personal").exists())
        self.assertEqual(["this is never read"], self.typed.answers)


class CommandTests(Base):
    def test_bare_taset_without_a_keyboard_prints_help_instead_of_waiting(self):
        with mock.patch.object(cli.sys, "argv", ["taset", "--home", self.home]), \
                mock.patch.object(cli.sys, "stdin", io.StringIO("")), \
                mock.patch.object(cli.sys, "stdout", self.out):
            self.assertEqual(2, cli.main())
        self.assertIn("taset reset", self.text())
        self.assertFalse(Path(self.home).exists())


if __name__ == "__main__":
    unittest.main()
