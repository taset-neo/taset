"""Remove recognizable credentials before storage or model delivery."""

import re

SECRETS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
    r"|\b(?:sk-(?:proj-)?[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16})\b"
    # Stripe, Slack, Google API, GitLab tokens and JSON Web Tokens.
    r"|\b(?:[sr]k_(?:live|test)_[A-Za-z0-9]{16,}|xox[abposr]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{35}"
    r"|glpat-[A-Za-z0-9_-]{20,}|eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})"
    r"|(?i:\b(?:authorization\s*:\s*bearer|bearer)\s+[A-Za-z0-9._~+/=-]{8,})"
    r"|(?i:\b(?:api[_ -]?key|access[_ -]?token|client[_ -]?secret|secret|password)\s*[:=]\s*[^\s,;]+)"
)


def scrub(value):
    if isinstance(value, str):
        value = SECRETS.sub("[credential removed]", value)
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
