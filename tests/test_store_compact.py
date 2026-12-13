import sqlite3

from taset_neo.store import Store

OLD = ("CREATE TABLE term(word TEXT NOT NULL, span TEXT REFERENCES span ON DELETE CASCADE, "
       "PRIMARY KEY(word,span))")


def layout(store):
    return store.db.execute("SELECT sql FROM sqlite_master WHERE name='term'").fetchone()[0].upper()


def test_new_workspaces_keep_one_copy_of_the_word_index(tmp_path):
    s = Store(str(tmp_path), "w")
    assert "WITHOUT ROWID" in layout(s)
    assert s.compact()["index_rebuilt"] is False
    s.db.close()


def test_compact_rebuilds_an_older_index_and_search_and_delete_still_work(tmp_path):
    s = Store(str(tmp_path), "w")
    s.db.close()
    db = sqlite3.connect(tmp_path / "w" / "memory.db")  # put the workspace back in the 0.7.1 layout
    db.executescript(f"DROP TABLE term; {OLD}; CREATE INDEX term_span ON term(span);")
    db.close()
    s = Store(str(tmp_path), "w")
    assert "WITHOUT ROWID" not in layout(s)
    kept = s.ingest("Dispatch", [{"text": "Larch closes Friday", "locator": "note"}], "a")
    gone = s.ingest("Other", [{"text": "Spruce ships Monday", "locator": "note"}], "b")
    rows = s.db.execute("SELECT count(*) FROM term").fetchone()[0]

    result = s.compact()

    assert result["index_rebuilt"] is True and "WITHOUT ROWID" in layout(s)
    assert s.db.execute("SELECT count(*) FROM term").fetchone()[0] == rows
    assert s.search("Larch")["items"][0]["text"] == "Larch closes Friday"
    s.delete(gone["source"])  # the cascade from span still clears the index
    assert not s.search("Spruce")["items"] and s.search("Larch")["items"]
    assert s.ingest("More", [{"text": "Cedar opens Tuesday", "locator": "note"}], "c")["source"] != kept["source"]
    assert s.search("Cedar")["items"]
    assert s.compact()["index_rebuilt"] is False  # running it again changes nothing
    s.db.close()
