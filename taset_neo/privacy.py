"""Remove recognizable credentials before storage or model delivery."""

import re

# Raise when the rules below change: workspaces saved under older rules are cleaned again (Store.rescrub).
RULES_VERSION = 2

SECRETS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
    r"|\b(?:sk-(?:proj-)?[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|A(?:KIA|SIA)[0-9A-Z]{16})\b"
    # Stripe, Slack, Google API, GitLab tokens and JSON Web Tokens.
    r"|\b(?:[sr]k_(?:live|test)_[A-Za-z0-9]{16,}|xox[abposr]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{35}"
    r"|glpat-[A-Za-z0-9_-]{20,}|eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})"
    # Hugging Face, Supabase, npm, PyPI, Resend, DigitalOcean and Shopify tokens.
    r"|\b(?:hf_[A-Za-z0-9]{30,}|sbp_[A-Za-z0-9]{40}|npm_[A-Za-z0-9]{36}|pypi-[A-Za-z0-9_-]{50,}"
    r"|re_[A-Za-z0-9]{8}_[A-Za-z0-9]{16,}|dop_v1_[a-f0-9]{64}|shp(?:at|ss|ca|pa)_[a-fA-F0-9]{32})\b"
    r"|(?i:\b(?:authorization\s*:\s*)?(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,})"
)

# A setting whose name says it holds a secret: DB_PASSWORD=..., "jwtSecret": "...", aws_secret_access_key = ...
# The sensitive word may sit anywhere in the name; names and values are bounded so long text stays fast.
_WORD = (r"pass(?:word|wd|phrase)|secret|token|api[_ -]?key|access[_ -]?key|private[_ -]?key"
         r"|signing[_ -]?key|session[_ -]?key|credentials?")
LABELLED = re.compile(
    # The word must end its part of the name (DB_PASSWORD, jwtSecret), so secretary= or max_tokens= are not names.
    r"(?i)(?<![A-Za-z0-9])(?P<name>[A-Za-z0-9_.-]{0,40}?(?:" + _WORD + r")(?-i:(?![a-z]))[A-Za-z0-9_.-]{0,40})"
    r"(?P<sep>[\"']?\s*[:=]\s*)"
    r"(?P<value>\"[^\"\n]{1,300}\"|'[^'\n]{1,300}'|[^\s,;\"'`]{1,300})"
)
# Values that are plainly not secrets, so code like max_tokens=1000 or USE_TOKEN=true stays readable.
_PLAIN = re.compile(r"""["']?(?:true|false|none|null|nil|yes|no|on|off|\d{1,6}|\$\{?\w+\}?|<[^>]*>)?["']?""",
                    re.IGNORECASE)
# A password inside an address: postgres://admin:hunter2@db.example.com keeps the user and the host.
URL_PASSWORD = re.compile(r"(?i)\b(?P<head>[a-z][a-z0-9+.-]{1,20}://[^\s:/@]{1,100}):[^\s@/]{1,200}@")


def _labelled(match):
    value = match["value"]
    if _PLAIN.fullmatch(value) or value.startswith(("[credential", "process.env", "os.environ", "env(")):
        return match[0]
    return f"{match['name']}{match['sep']}[credential removed]"


def scrub(value):
    if isinstance(value, str):
        value = SECRETS.sub("[credential removed]", value)
        value = URL_PASSWORD.sub(lambda m: m["head"] + ":[credential removed]@", value)
        value = LABELLED.sub(_labelled, value)
        from .governance import redaction_patterns

        for name, pattern in redaction_patterns():
            value = pattern.sub(f"[{name} removed]", value)
        return value
    if isinstance(value, list):
        return [scrub(item) for item in value]
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    return value


QUERY = re.compile(r"((?:https?://)?(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}(?::\d+)?(?:/[^\s?#]*)?)[?#][^\s\"'<>)\]]+")


def strip_queries(value):
    """Web addresses without what follows ? or #: search words, session ids and tracking codes stay on this
    Mac when memory is handed to a connected agent. The page (site and path) is kept."""
    if isinstance(value, str):
        return QUERY.sub(lambda m: m.group(1) + "?…", value) if ("?" in value or "#" in value) else value
    if isinstance(value, list):
        return [strip_queries(item) for item in value]
    if isinstance(value, dict):
        return {k: strip_queries(v) for k, v in value.items()}
    return value


def scrub_spans(spans):
    """Carry private-key redaction across a line, OCR box or chunk boundary."""
    output = []
    private = False
    for span in spans:
        text = span["text"]
        parts = []
        pos = 0
        for marker in re.finditer(r"-----(BEGIN|END) [A-Z ]*PRIVATE KEY-----", text):
            if not private:
                parts.append(text[pos : marker.start()])
            private = marker.group(1) == "BEGIN"
            if private:
                parts.append("[credential removed]")
            pos = marker.end()
        if not private:
            parts.append(text[pos:])
        output.append(scrub({**span, "text": "".join(parts) or "[credential removed]"}))
    return output
