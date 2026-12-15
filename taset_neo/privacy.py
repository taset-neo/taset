"""Remove recognizable credentials before storage or model delivery."""

import re

from . import credentials

# Raise when the rules below change: workspaces saved under older rules are cleaned again (Store.rescrub).
RULES_VERSION = 3


def scrub(value):
    if isinstance(value, str):
        value = credentials.remove(value)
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
        for marker in re.finditer(r"-----(BEGIN|END) (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----", text):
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
