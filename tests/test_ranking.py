"""What search puts first, in a compact workspace."""
import time

import pytest

from taset_neo.store import Store


@pytest.fixture
def s(tmp_path):
    store = Store(str(tmp_path), "w")
    yield store
    store.db.close()


def note(s, text, name="note", agent=True):
    return s.ingest(name, [{"text": text, "locator": "n"}], text + name, agent, "note")["source"]


def screen(s, n, *texts, title="Reading", agent=True):
    return s.ingest("Activity", [{"text": t, "locator": "x", "window_title": title, "application": "Chrome",
                                  "captured_at": f"2026-12-01T{n // 60:02d}:{n % 60:02d}:00Z"} for t in texts],
                    f"r{n}", agent, "window")["source"]


def texts(found):
    return [i["text"] for i in found["items"]]


def test_a_rare_word_beats_a_long_page_of_everyday_words(s):
    note(s, "Halcyon signs at 42 per seat")
    for n in range(20):
        note(s, f"what did they say and how much would they pay for it, and who would sign per page {n} " + "and so on " * 20)
    assert texts(s.search("how much did they say Halcyon would pay per seat"))[0].startswith("Halcyon")


def test_the_newer_of_two_matching_facts_comes_first(s, monkeypatch):
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)  # even when both were saved in the same instant
    note(s, "The Orchid launch is March 4")
    note(s, "The Orchid launch moved to April 18 since the audit is late")
    assert "April 18" in texts(s.search("when is the Orchid launch"))[0]


def test_versions_of_one_page_do_not_crowd_out_other_answers(s):
    note(s, "The Orchid audit found two gaps in the access logs")
    for n in range(12):
        note(s, f"Orchid audit checklist template for every team that ships software, page {n}")
    found = texts(s.search("Orchid audit", 5))
    assert "The Orchid audit found two gaps in the access logs" in found
    assert len(found) == 5  # the versions still fill what is left


def test_a_matching_window_title_shows_the_text_under_it(s):
    screen(s, 1, "PAY-731 double charge", "Cause of the double charge: the retry job ignores its key",
           title="PAY-731 double charge")
    assert texts(s.search("double charge")) == ["Cause of the double charge: the retry job ignores its key"]
    assert texts(s.search("PAY-731")) == ["PAY-731 double charge"]  # nothing else matched: the title is the answer


def test_a_word_in_the_meeting_name_helps(s):
    note(s, "Priya will send the contract", "Standup")
    note(s, "Priya will send the contract soon", "Legal review")
    assert s.search("standup Priya contract")["items"][0]["source"] == "Standup"


def test_repeated_text_returns_the_newest_copy_an_agent_may_read(s):
    first = screen(s, 1, "Quarterly numbers")
    shared = screen(s, 2, "Quarterly numbers")
    private = screen(s, 3, "Quarterly numbers", agent=False)
    where = lambda **k: [i["citation"].split(".")[0] for i in s.search("quarterly", **k)["items"]]  # noqa: E731
    assert where() == [private] and where(agent=True) == [shared]
    assert where(until="2026-12-01T00:01:30Z") == [first]
    s.compact()
    assert where() == [private] and where(agent=True) == [shared]


def test_only_private_matches_give_an_agent_nothing(s):
    note(s, "Runway is eighteen months", agent=False)
    assert s.search("runway", agent=True) == {"status": "insufficient", "items": []}
