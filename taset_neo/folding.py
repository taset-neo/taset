"""Workspace format 2: text that repeats is indexed once, and excerpts are compressed before they are sealed.

A screen is read every few seconds and mostly shows what it showed before: on a real workspace 95% of saved
paragraphs were exact repeats, each with its own copy of the word index. Here every distinct text is one
``passage``; the word index points at passages, and each excerpt names its passage. Nothing is summarized or
dropped: every excerpt keeps its citation, its time and its exact words.

New workspaces start in this format and stay small. Older ones change when their owner runs ``taset compact``
(or presses "Free up space"), because versions of Taset before this one cannot open format 2.
"""

import shutil
import zlib

from .common import words

VERSION = 2
PACKED = b"\x01"  # first byte of a compressed excerpt; plain ones are JSON and never start with it
# Part of the format: excerpts written with this dictionary can only be read with exactly these bytes.
_DICTIONARY = (
    b'"heading":"","project":"","recorded_at":"","session_id":"","role":"assistant""role":"user""channel":"agent"'
    b'"text":"{"application":"Google Chrome","bounds":[0,0,1440,900],"captured_at":"2026-12-01T00:00:00-08:00",'
    b'"channel":"screen","locator":"window","method":"accessibility","text":"","url":"https://www.","window_title":"'
)

SCHEMA = (
    "CREATE TABLE passage(id INTEGER PRIMARY KEY, tag BLOB NOT NULL UNIQUE)",
    """CREATE TABLE word(tag BLOB NOT NULL, passage INTEGER NOT NULL REFERENCES passage ON DELETE CASCADE,
       PRIMARY KEY(tag,passage)) WITHOUT ROWID""",
    "CREATE INDEX word_passage ON word(passage)",
    "ALTER TABLE span ADD COLUMN passage INTEGER",
)
# Created after the rows are filled in. When the last excerpt with a text goes, its index entries go too.
LINKS = (
    "CREATE INDEX span_passage ON span(passage)",
    """CREATE TRIGGER span_deleted AFTER DELETE ON span WHEN old.passage IS NOT NULL BEGIN
         DELETE FROM passage WHERE id=old.passage AND NOT EXISTS(SELECT 1 FROM span WHERE passage=old.passage);
       END""",
    """CREATE TRIGGER span_reworded AFTER UPDATE OF passage ON span
         WHEN old.passage IS NOT NULL AND old.passage IS NOT new.passage BEGIN
         DELETE FROM passage WHERE id=old.passage AND NOT EXISTS(SELECT 1 FROM span WHERE passage=old.passage);
       END""",
)


def pack(data):
    c = zlib.compressobj(6, zlib.DEFLATED, -15, 9, zlib.Z_DEFAULT_STRATEGY, _DICTIONARY)
    small = PACKED + c.compress(data) + c.flush()
    return small if len(small) < len(data) else data


def unpack(data):
    return zlib.decompressobj(-15, _DICTIONARY).decompress(data[1:]) if data[:1] == PACKED else data


def active(db):
    """Read each time: another Taset process may have converted the workspace since this one opened it."""
    return db.execute("PRAGMA user_version").fetchone()[0] >= VERSION


def create(db):
    """Set up a new workspace. The caller holds the transaction."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='term'").fetchone():
        db.execute("PRAGMA user_version=1")  # an older version stopped while setting this one up; leave it as it is
        return
    for statement in SCHEMA + LINKS:
        db.execute(statement)
    db.execute(f"PRAGMA user_version={VERSION}")


def word_tag(store, word):
    return bytes.fromhex(store.tag("term", word.encode())[:16])


def passage(store, text):
    """The id of this text's passage, indexing its words the first time it is seen."""
    tag = bytes.fromhex(store.tag("passage", text.encode())[:32])
    row = store.db.execute("SELECT id FROM passage WHERE tag=?", (tag,)).fetchone()
    if row:
        return row[0]
    number = store.db.execute("INSERT INTO passage(tag) VALUES(?)", (tag,)).lastrowid
    store.db.executemany("INSERT OR IGNORE INTO word VALUES(?,?)", ((word_tag(store, w), number) for w in words(text)))
    return number


def need_room(store, wanted):
    free = shutil.disk_usage(store.directory).free
    if free < wanted:
        raise ValueError(f"this needs about {wanted / 1e9:.1f} GB free while it works and the disk has "
                         f"{free / 1e9:.1f} GB. Your memory is intact. Free some space and run it again")


def convert(store):
    """Change an older workspace to format 2 in one transaction: it finishes completely or changes nothing.
    Returns whether anything changed. Other Taset processes can read, but not save, while it runs."""
    db = store.db
    if active(db):
        return False
    count, size = db.execute("SELECT count(*), COALESCE(sum(length(body)),0) FROM span").fetchone()
    need_room(store, 2 * (size + 250 * count) + 50_000_000)
    # What is replaced is ciphertext and keyed tags, and compact() rewrites the whole file straight after, so
    # wiping gigabytes of old index page by page would only fill the disk.
    db.execute("PRAGMA secure_delete=OFF")
    try:
        with store.tx():
            if active(db):
                return False
            for statement in SCHEMA:
                db.execute(statement)
            last = 0
            while rows := db.execute("SELECT rowid AS n, id, body FROM span WHERE rowid>? ORDER BY rowid LIMIT 5000",
                                     (last,)).fetchall():
                changed = []
                for row in rows:
                    item = store.open(row["id"], row["body"])
                    changed.append((store.seal(row["id"], item, small=True), passage(store, item.get("text", "")), row["n"]))
                db.executemany("UPDATE span SET body=?, passage=? WHERE rowid=?", changed)
                last = rows[-1]["n"]
            for statement in LINKS:
                db.execute(statement)
            db.execute("DROP TABLE term")
            db.execute(f"PRAGMA user_version={VERSION}")
    finally:
        db.execute("PRAGMA secure_delete=ON")
    return True
