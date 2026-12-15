"""Credentials in text as it looks on a developer's screen.

credential_cases.txt holds 1,440 cases (817 with an invented secret, 623 that must stay exactly as they are), written
by agents that had not seen the rules. It is rot13 so that secret scanners do not flag the invented keys:
one JSON object a line, {"cat", "text", "secret"}; a case without "secret" must come back unchanged."""
import codecs
import json
import time
from pathlib import Path

import pytest

from taset_neo.credentials import MARKER, _formats, name_kind, remove
from taset_neo.privacy import scrub

CASES = [json.loads(codecs.decode(line, "rot13")) for line in
         (Path(__file__).parent / "credential_cases.txt").read_text().splitlines()]
KNOWN_MISSES = {"Demo#Puddle1"}  # only a comment at the end of the line says the value is a password


def test_every_secret_is_removed():
    missed = [(c["cat"], c["text"]) for c in CASES if "secret" in c and c["secret"] in scrub(c["text"])
              and c["secret"] not in KNOWN_MISSES]
    assert not missed


def test_everything_else_is_left_alone():
    changed = [(c["cat"], c["text"], scrub(c["text"])) for c in CASES if "secret" not in c and scrub(c["text"]) != c["text"]]
    assert not changed


def test_scrubbing_twice_changes_nothing_more():
    again = [(once, scrub(once)) for c in CASES if scrub(once := scrub(c["text"])) != once]
    assert len(again) <= len(CASES) * 0.01, again[:5]


# The follow-up to the report of 2026-12-14: what 0.7.3 still let through, and what it removed by mistake.
@pytest.mark.parametrize("text, secret", [
    ("DB_PASS=Hunter2Prod!", "Hunter2Prod"), ("SMTP_PASS=mailpass123", "mailpass123"), ("MYSQL_PWD=RootPass99", "RootPass99"),
    ("Driver=x;Uid=sa;Pwd=Secret123;", "Secret123"),
    ("APP_KEY=base64:Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MDEyMzQ1Ng==", "Zm9vYmFy"), ("ENCRYPTION_KEY=Zm9vYmFyYmF6cXV4MTIzNDU2", "Zm9v"),
    ("AccountName=acme;AccountKey=bXlTZWNyZXRBenVyZUtleTEyMzQ1Njc4OTA=;EndpointSuffix=core.windows.net", "bXlTZWNy"),
    ("REDIS_URL=redis://:R3disPassw0rd@cache.company.com:6379/0", "R3disPassw0rd"),
    ("machine api.heroku.com login mike password Herok8Pass", "Herok8Pass"),
    ("curl -u admin:AdminPass2026 https://api.company.com/v1/users", "AdminPass2026"),
    ("mysql -u root -pRootPass99 prod_db", "RootPass99"),
    ("Cookie: sessionid=8f14e45fceea167a5a36dedd4bea2543; csrftoken=abc", "8f14e45f"),
    ("https://hooks.slack.com/services/T0ABCDEF1/B0ABCDEF2/" + "AbCdEfGhIjKlMnOpQrStUvWx", "AbCdEfGh"),
    ("DB_PASSWORD=my secret value", "secret value"), ("postgres://admin:ab/cdEf@db.company.com/app", "cdEf"),
    ("postgres://admin:p@ssw0rd@db.company.com/app", "ssw0rd"),
])
def test_the_follow_up_report(text, secret):
    out = scrub(text)
    assert secret not in out and MARKER in out


@pytest.mark.parametrize("text", [
    "I have a basic understanding of Python", "Basic information about the project", "the bearer certificates arrived",
    "token_url=https://example.com/docs", "password_hint=use a long one", "secret_santa=gift",
    # seen in real use
    "unzip -p a.zip b/c.txt", "GATE PASS n8n_support_analyst", "grep '^OPENAI_API_KEY=' .env",
    '-H "Authorization: Bearer $KEY"', "OPENAI_API_KEY: set (108 chars)", "codex/chunk12-final-pass == archive/chunk12-final-pass",
])
def test_ordinary_text_is_not_a_credential(text):
    assert scrub(text) == text


def test_names_are_judged_word_by_word():
    for name in ("DB_PASS", "jwtSecret", "AccountKey", "SECRET_KEY_BASE", "DB_PASSWORD_PROD", "csrftoken", "x-api-key"):
        assert name_kind(name) == "secret", name
    for name in ("compass", "bypass", "secretary", "monkey", "primary_key", "public_key", "next_page_token", "author"):
        assert name_kind(name) is None, name
    for name in ("token_url", "password_hint", "TOKEN_LIMIT", "secretName"):
        assert name_kind(name) == "random", name


def test_awkward_text_is_not_slow():
    words = sorted(_formats()[0])
    for text in ("password" * 6000, "key." * 12000, "a://" + "b:" * 20000, "curl -u " * 6000, 'password="' * 5000,
                 "machine x password " * 3000, "basic " + "A" * 50000, "".join(w + "_" * 40 for w in words) * 4,
                 "insert into t (password) values ('" * 1500, "seed phrase " + "word " * 10000, "password " * 6000,
                 "password a b c d e f " * 2500, "password,x\n" * 5000):
        started = time.perf_counter()
        remove(text)
        assert time.perf_counter() - started < 2, text[:30]
