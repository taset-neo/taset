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
