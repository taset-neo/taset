import json
import re
import uuid


def uid():
    return uuid.uuid4().hex


def canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()


def words(text):
    return set(re.findall(r"[^\W_]+", text.casefold(), re.UNICODE))
