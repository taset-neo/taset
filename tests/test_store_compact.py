"""Compaction makes a workspace smaller and loses nothing: same answers, same citations, same times."""
import json
import time
import shutil
import sqlite3
from collections import namedtuple

import pytest

from taset_neo import folding, timeline
from taset_neo.store import Store

OLD = """
CREATE TABLE span(id TEXT PRIMARY KEY, source TEXT REFERENCES source ON DELETE CASCADE,
  pos INTEGER NOT NULL, body BLOB NOT NULL);
CREATE TABLE term(word TEXT NOT NULL, span TEXT {} REFERENCES span ON DELETE CASCADE, PRIMARY KEY(word,span)) {};
CREATE INDEX term_span ON term(span);
PRAGMA user_version=1;
"""
LAYOUTS = {"0.7.1": ("", ""), "0.7.4": ("NOT NULL", "WITHOUT ROWID")}


def old_store(folder, layout="0.7.4"):
    """A workspace as an earlier version of Taset made it."""
    Store(str(folder), "w").db.close()  # makes the folder and its key
    for file in (folder / "w").glob("memory.db*"):
        file.unlink()
    db = sqlite3.connect(folder / "w" / "memory.db")
    db.executescript(OLD.format(*LAYOUTS[layout]))
    db.close()
    (folder / "w" / "memory.db").chmod(0o600)
    return Store(str(folder), "w")


def count(store, table):
    return store.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def fill(store, readings=40):
    """A screen that mostly repeats itself, plus a note, a shared source and one only for a task."""
    menu = ["File Edit View Window Help", "Inbox Drafts Sent", "Naïve café: £40 über alles"]
    for n in range(readings):
        at = f"2026-11-{20 + n % 3}T{9 + n // 12:02d}:{n % 12 * 5:02d}:00Z"
        lines = [*menu, f"Order {n} for Larch" if n % 5 == 0 else "No new orders"]
        store.ingest(f"Activity {n}", [{"text": t, "locator": f"{at} · Mail", "captured_at": at, "channel": "screen",
                                        "application": "Mail", "window_title": "Mail"} for t in lines],
                     f"r{n}", n % 2 == 0, "window")
    store.ingest("Dispatch", [{"text": "Larch closes Friday", "locator": "note"}], "note", True)
    store.ingest("Copy", [{"text": "Larch closes Friday", "locator": "note"}], "copy")
    store.ingest("Task", [{"text": "Spruce ships Monday", "locator": "note", "task": "ship"}], "task")


def answers(store):
    """Everything a person or an agent can get out."""
    found = {}
    for query in ("Larch", "larch friday", "file", "inbox order 5", "café", "spruce", "missing", "no new orders"):
        for agent in (False, True):
            for extra in ({}, {"since": "2026-11-21T00:00:00Z", "until": "2026-11-22T00:00:00Z"},
                          {"channel": "screen"}, {"task": "ship"}):
                found[f"{query} {agent} {extra}"] = store.search(query, 20, agent, learn=False, **extra)
    found["evidence"] = [store.evidence(r[0], task="ship") for r in store.db.execute("SELECT id FROM span ORDER BY id")]
    found["times"] = [tuple(r) for r in store.db.execute("SELECT span, at FROM event_time ORDER BY span")]
    found["days"] = timeline.days(store)
    found["sources"] = store.sources()
    return json.dumps(found, sort_keys=True, default=str)


@pytest.mark.parametrize("layout", LAYOUTS)
def test_compacting_an_older_workspace_changes_no_answer(tmp_path, layout):
    s = old_store(tmp_path, layout)
    fill(s)
    before, excerpts = answers(s), count(s, "span")
    assert not folding.active(s.db)

    result = s.compact()

    assert result["folded"] is True and result["bytes_after"] < result["bytes_before"]
    assert answers(s) == before and count(s, "span") == excerpts
    assert not s.db.execute("SELECT 1 FROM sqlite_master WHERE name='term'").fetchone()
    assert s.db.execute("PRAGMA secure_delete").fetchone()[0] == 1
    assert s.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert not s.db.execute("PRAGMA foreign_key_check").fetchall()
    assert s.compact()["folded"] is False and answers(s) == before  # again changes nothing
    s.db.close()
    s = Store(str(tmp_path), "w")
    assert answers(s) == before
    s.db.close()


def test_a_new_workspace_answers_like_an_old_one_and_indexes_repeats_once(tmp_path):
    (tmp_path / "old").mkdir()
    old, new = old_store(tmp_path / "old"), Store(str(tmp_path / "new"), "w")
    fill(old)
    fill(new)
    assert folding.active(new.db) and new.compact()["folded"] is False
    for query in ("larch friday", "file", "café", "order"):
        texts = [[i["text"] for i in s.search(query, 20, learn=False)["items"]] for s in (old, new)]
        assert texts[0] == texts[1] and texts[0]
    distinct = {new.open(r[0], r[1])["text"] for r in new.db.execute("SELECT id, body FROM span")}
    assert count(new, "passage") == len(distinct) < count(new, "span") / 5
    old.db.close()
    new.db.close()


@pytest.mark.parametrize("converted", [True, False])
def test_deleting_and_correcting_leave_no_words_behind(tmp_path, converted):
    s = old_store(tmp_path) if converted else Store(str(tmp_path), "w")
    one = s.ingest("One", [{"text": "Shared line", "locator": "a"}, {"text": "Spruce secret", "locator": "b"}], "1")
    two = s.ingest("Two", [{"text": "Shared line", "locator": "a"}], "2")
    if converted:
        s.compact()
    s.delete(one["source"])
    assert not s.search("spruce")["items"] and len(s.search("shared")["items"]) == 1
    assert count(s, "passage") == 1 and count(s, "word") == 2
    s.revise(two["source"], 1, ref=f"{two['source']}.1.1", text="Cedar opens")
    assert not s.search("shared")["items"] and s.search("cedar")["items"]
    with s.tx():
        s._reword_span(f"{two['source']}.2.1", {"text": "Birch", "locator": "a"})  # what the privacy clean-up does
    assert not s.search("cedar")["items"] and s.search("birch")["items"] and count(s, "word") == 1
    s.delete(two["source"])
    assert count(s, "passage") == count(s, "word") == 0
    s.db.close()


def test_a_failure_half_way_changes_nothing(tmp_path, monkeypatch):
    s = old_store(tmp_path)
    fill(s, 5)
    before, real, calls = answers(s), folding.passage, []

    def fails(store, text):
        calls.append(text)
        if len(calls) > 10:
            raise OSError("disk full")
        return real(store, text)
    monkeypatch.setattr(folding, "passage", fails)
    with pytest.raises(OSError):
        s.compact()
    assert not folding.active(s.db) and answers(s) == before
    monkeypatch.undo()
    assert s.compact()["folded"] is True and answers(s) == before
    s.db.close()


def test_a_full_disk_is_refused_before_anything_changes(tmp_path, monkeypatch):
    s = old_store(tmp_path)
    fill(s, 5)
    before = answers(s)
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: namedtuple("U", "total used free")(1, 1, 1000))
    with pytest.raises(ValueError, match="GB free"):
        s.compact()
    assert not folding.active(s.db) and answers(s) == before
    s.db.close()


def test_another_open_taset_carries_on_after_the_change(tmp_path):
    s = old_store(tmp_path)
    fill(s, 5)
    other = Store(str(tmp_path), "w")
    s.compact()
    assert other.search("Larch")["items"]
    other.ingest("More", [{"text": "Cedar opens Tuesday", "locator": "note"}], "c")
    assert s.search("Cedar")["items"]
    s.db.close()
    other.db.close()


def test_a_newer_format_is_refused_untouched(tmp_path):
    s = Store(str(tmp_path), "w")
    s.db.execute("PRAGMA user_version=3")
    s.db.close()
    with pytest.raises(ValueError, match="newer workspace format"):
        Store(str(tmp_path), "w")


def test_the_command_waits_for_an_open_recorder(tmp_path, monkeypatch, capsys):
    from taset_neo import cli, recorder
    s = old_store(tmp_path)
    fill(s, 3)
    s.db.close()
    monkeypatch.setattr("sys.argv", ["taset", "--home", str(tmp_path), "--workspace", "w", "compact"])
    monkeypatch.setattr(recorder, "running_elsewhere", lambda _d: True)
    assert cli.main() == 2 and "Quit it" in capsys.readouterr().err
    monkeypatch.setattr(recorder, "running_elsewhere", lambda _d: False)
    assert cli.main() == 0 and '"folded": true' in capsys.readouterr().out


def test_compacting_changes_no_answer_when_many_things_were_saved_in_one_instant(tmp_path, monkeypatch):
    """Windows clocks move in steps, so saves can share a time; the order they were saved in decides."""
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    s = old_store(tmp_path)
    fill(s, 12)
    before = answers(s)
    s.compact()
    assert answers(s) == before
    s.db.close()
