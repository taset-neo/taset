from taset_neo import mac_permissions
from taset_neo.desktop_today import story


def test_story_names_the_span_and_top_apps():
    data = {"readings": 6, "first": "2026-11-28T09:06:00", "last": "2026-11-28T10:38:00",
            "apps": [{"app": "Chrome"}, {"app": "Safari"}, {"app": "Slack"}, {"app": "Notes"}]}
    assert story(data) == "From 09:06 to 10:38, mostly in Chrome, Safari and Slack."
    assert story({**data, "apps": [{"app": "Zoom"}]}) == "From 09:06 to 10:38, mostly in Zoom."
    assert story({"readings": 0}).startswith("Your day")


def test_pane_name_follows_macos(monkeypatch):
    import platform
    monkeypatch.setattr(platform, "mac_ver", lambda: ("27.0.1", ("", "", ""), "arm64"))
    assert mac_permissions.pane_name("accessibility") == "Device Control and Data Access"
    monkeypatch.setattr(platform, "mac_ver", lambda: ("15.4", ("", "", ""), "arm64"))
    assert mac_permissions.pane_name("accessibility") == "Accessibility"
    assert mac_permissions.pane_name("screen") == "Screen Recording"


def test_unknown_apps_get_their_installed_name():
    from taset_neo import activity
    found = lambda b: "/Applications/Comfy Desktop.app\n"  # noqa: E731
    assert activity.installed_name("com.comfy.241012ess7yxs0e", find=found) == "Comfy Desktop"
    assert activity.app_label("com.comfy.241012ess7yxs0e") == "Comfy Desktop"  # remembered
    assert activity.installed_name("org.nowhere.zzzunknown", find=lambda b: "") is None
    assert activity.app_label("org.nowhere.zzzunknown") == "zzzunknown"


def test_all_memory_consent_says_other_agents_load_their_own_tools():
    import inspect
    from taset_neo import desktop_chat
    assert "Codex" in desktop_chat.OTHER_TOOLS and "your own settings" in desktop_chat.OTHER_TOOLS
    for dialog in (desktop_chat.ChatPage._scope_chosen, desktop_chat.ChatPage.ask_scope):
        assert "OTHER_TOOLS" in inspect.getsource(dialog)  # both places that grant all memory say it


def test_first_run_refusal_is_not_blamed_on_an_update():
    from taset_neo.desktop_recording import problem
    first = problem({"state": "no_permission", "stopped_at": None})
    assert "hasn't allowed" in first and "update" not in first
    later = problem({"state": "no_permission", "stopped_at": 1_796_000_000})
    assert later.startswith("Recording stopped at ") and "update" in later
    assert problem({"state": "recording"}) is None
