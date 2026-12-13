import time

import pytest

from taset_neo import activity, agent_traces, retention
from taset_neo.store import Store

DAY = 86400


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path), "w")
    yield s
    s.db.close()


def add(store, name, identity, text, kind="text"):
    return store.ingest(name, [{"text": text, "locator": "x"}], identity, False, kind)["source"]


def test_default_keeps_everything(store):
    add(store, activity.SOURCE_PREFIX + "Safari", "r1", "Atlas launch plan", "window")
    assert retention.days(store) == 0
    assert retention.prune(store, now=time.time() + 400 * DAY) == {"keep_days": 0, "deleted": 0}


def test_only_old_recordings_and_agent_work_are_removed(store):
    add(store, activity.SOURCE_PREFIX + "Safari", "r1", "Atlas launch plan", "window")
    add(store, agent_traces.SOURCE_PREFIX + "Claude Code · billing", "t1", "ran pytest", "session")
    add(store, "Dispatch note", "n1", "Larch closes Friday")
    retention.configure(store, 30)
    assert retention.prune(store)["deleted"] == 0  # nothing is old yet
    assert retention.prune(store, now=time.time() + 31 * DAY)["deleted"] == 2
    assert not store.search("Atlas")["items"] and not store.search("pytest")["items"]
    assert store.search("Larch")["items"]  # your own notes stay


def test_only_listed_periods_are_accepted(store):
    with pytest.raises(ValueError):
        retention.configure(store, 7)
    assert retention.configure(store, 90) == {"keep_days": 90}
