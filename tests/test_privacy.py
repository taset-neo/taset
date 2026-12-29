import pytest

from taset_neo.privacy import scrub


# Some shapes are split so that secret scanners don't mistake these made-up values for real ones.
@pytest.mark.parametrize("secret", [
    "sk-proj-abcdefghijklmnopqrstuvwxyz123",
    "sk-ant-api03-abcdefghijklmnopqrstuvwxyz",
    "sk_" + "live_51HabcdefghijklmnopqrstuvWXYZ",
    "rk_" + "test_51HabcdefghijklmnopqrstuvWXYZ",
    "xox" + "b-123456789012-1234567890123-AbCdEfGhIjKlMnOpQrStUvWx",
    "AIzaSyA1234567890abcdefghijklmnopqrstuv",
    "glpat-abcdefghij1234567890",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
])
def test_common_token_shapes_are_removed(secret):
    out = scrub(f"pasted {secret} into the terminal")
    assert secret not in out and "[credential removed]" in out


def test_key_and_token_pages_are_never_saved():
    from taset_neo.activity import sensitive_page, sensitive_window
    for url in ("https://platform.claude.com/settings/keys", "https://platform.openai.com/api-keys",
                "https://github.com/settings/tokens", "https://gitlab.com/-/user_settings/personal-access-tokens",
                "https://checkout.stripe.com/c/pay/x"):
        assert sensitive_page(url), url
    for url in ("https://docs.example.com/atlas", "https://github.com/acme/keyring"):
        assert not sensitive_page(url), url
    assert sensitive_window("API keys | Claude Platform") and sensitive_window("Personal access tokens")
    assert not sensitive_window("Atlas launch plan")


def test_agents_get_the_page_without_what_follows_the_question_mark():
    from taset_neo.privacy import strip_queries
    out = strip_queries({"excerpt": "google.com/search?q=cheap+flights&sxsrf=AKL5 then docs", "n": 3,
                         "items": ["https://aistudio.google.com/billing?billing=01E916-B95212 ok"]})
    assert out == {"excerpt": "google.com/search?… then docs", "n": 3,
                   "items": ["https://aistudio.google.com/billing?… ok"]}
    plain = "Is example.com down? Did Priya reply? See https://docs.example.com/atlas and [787da3a1.1.3]."
    assert strip_queries(plain) == plain


def test_labelled_secrets_are_removed_and_plain_words_are_kept():
    assert "hunter2" not in scrub("client_secret: hunter2hunter2")
    assert "hunter2" not in scrub("secret=hunter2hunter2")
    text = "The secret to the launch is timing. Tokens per minute went up."
    assert scrub(text) == text


# Reported 2026-12-14: names with a prefix (DB_PASSWORD) passed unchanged, as did passwords in addresses and
# Basic auth. All values are made up; some are split so secret scanners don't flag them.
@pytest.mark.parametrize("line, secret", [
    ("DB_PASSWORD=SuperSecretProdPass99!", "SuperSecretProdPass99!"),
    ("POSTGRES_PASSWORD=my_live_db_pass", "my_live_db_pass"),
    ("JWT_SECRET=a9f8d7c6b5e4f3a2109876543210abcd", "a9f8d7c6b5e4f3a2109876543210abcd"),
    ("OPENAI_API_KEY=custom_key_value_123456", "custom_key_value_123456"),
    ("STRIPE_CLIENT_SECRET=cs_" + "live_abcdef1234567890", "abcdef1234567890"),
    ("DATABASE_URL=postgres://admin:RealProdPass123@db.company.com:5432/app", "RealProdPass123"),
    ("Authorization: Basic YWRtaW46c3VwZXJzZWNyZXQ=", "YWRtaW46c3VwZXJzZWNyZXQ="),
    ("SUPABASE_KEY=sbp_" + "0123456789abcdef0123456789abcdef01234567", "0123456789abcdef0123456789abcdef01234567"),
    ("HF_TOKEN=hf_" + "AbCdEfGhIjKlMnOpQrStUvWxYz012345", "AbCdEfGhIjKlMnOpQrStUvWxYz012345"),
    ("RESEND_KEY=re_" + "AbCdEfGh_123456789012345678", "123456789012345678"),
    ("export AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMIK7MDENGbPxRfiCYEXAMPLEKEY", "wJalrXUtnFEMIK7MDENGbPxRfiCYEXAMPLEKEY"),
    ('"DB_PASSWORD": "two words here",', "two words here"),
    ("spring.datasource.password = s3cr3tValue", "s3cr3tValue"),
    ("jwtSecret: abcdef123456", "abcdef123456"),
    ("Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA=="),
])
def test_prefixed_names_addresses_and_basic_auth_are_removed(line, secret):
    out = scrub(line)
    assert secret not in out and "[credential removed]" in out, out
    assert out.count("[credential removed]") == 1, out


def test_an_address_keeps_its_user_and_host():
    out = scrub("postgres://admin:RealProdPass123@db.company.com:5432/app")
    assert out == "postgres://admin:[credential removed]@db.company.com:5432/app"


@pytest.mark.parametrize("text", [
    "max_tokens=1000", "USE_TOKEN=true", "API_KEY=${OPENAI_API_KEY}", "secretary=Jane", "author=Shubham",
    "the password policy is strict", "The secret to the launch is timing. Tokens per minute went up.",
    "see https://docs.example.com/a and git@github.com:acme/x.git", "password_required: false",
])
def test_settings_that_are_not_secrets_stay_readable(text):
    assert scrub(text) == text


def test_long_text_is_scrubbed_quickly():
    import time
    text = "lorem ipsum dolor " * 5000 + "x" * 5000 + " token" * 2000 + " DB_PASSWORD=abc123xyz"
    started = time.perf_counter()
    out = scrub(text)
    assert "abc123xyz" not in out and time.perf_counter() - started < 1.0


def test_rescrub_cleans_what_older_rules_saved(tmp_path, monkeypatch):
    from taset_neo import store as store_module
    from taset_neo.store import Store
    s = Store(tmp_path, "w")
    passthrough = lambda value: value  # noqa: E731  (how 0.7.2 and earlier let these through)
    monkeypatch.setattr(store_module, "scrub", passthrough)
    monkeypatch.setattr(store_module, "scrub_spans", passthrough)
    s.ingest("deploy DB_PASSWORD=OldLeakValue77", [{"text": "env shows DB_PASSWORD=OldLeakValue77 for prod"}],
             identity="t/1")
    monkeypatch.undo()
    assert not s.rescrub_needed()  # a new workspace starts under today's rules: nothing older to clean
    s.setting_set("privacy_rules", "1")  # as a workspace from 0.7.2 is
    assert s.rescrub_needed()
    assert s.search("OldLeakValue77")["items"]
    counts = s.rescrub()
    assert counts["excerpts_cleaned"] == 1 and counts["sources_cleaned"] == 1
    assert not s.search("OldLeakValue77")["items"]  # gone from the word index too
    hits = s.search("prod")["items"]
    assert hits and "OldLeakValue77" not in str(hits) and "DB_PASSWORD=[credential removed]" in str(hits)
    assert not s.rescrub_needed() and s.rescrub()["excerpts_cleaned"] == 0


def test_agents_never_get_secrets_saved_under_older_rules(tmp_path, monkeypatch):
    import asyncio
    import json
    from taset_neo import store as store_module
    from taset_neo.agent import make_server
    from taset_neo.store import Store
    s = Store(tmp_path, "w")
    passthrough = lambda value: value  # noqa: E731
    monkeypatch.setattr(store_module, "scrub", passthrough)
    monkeypatch.setattr(store_module, "scrub_spans", passthrough)
    s.ingest("notes", [{"text": "atlas deploy uses OPENAI_API_KEY=OldLeakValue88"}], identity="t/2", agent=True)
    monkeypatch.undo()  # not rescrubbed yet: the server itself must catch it
    from mcp.shared.memory import create_connected_server_and_client_session

    async def ask():
        async with create_connected_server_and_client_session(make_server(s)._mcp_server) as client:
            return await client.call_tool("context_search", {"query": "atlas"})
    text = json.dumps([getattr(c, "text", "") for c in asyncio.run(ask()).content])
    assert "atlas deploy" in text and "OldLeakValue88" not in text and "[credential removed]" in text
