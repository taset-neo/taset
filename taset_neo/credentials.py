"""Find credentials in text and replace them with a marker.

Three layers, each for what the others cannot see:
  formats   keys recognizable by their own shape (secret_rules.json, from gitleaks, plus a few here)
  context   places where a secret has a known position: addresses, headers, cookies, command flags, .netrc, XML
  names     NAME = value, where the words of the name say it is a secret (DB_PASS, jwtSecret, AccountKey)

Names are split into words and judged in code, not by one pattern: ``compass`` is not ``pass``, and
``token_url`` or ``secret_santa`` lose their value only when the value itself looks like a key."""
import base64
import binascii
import json
import math
import re
from functools import lru_cache
from pathlib import Path

MARKER = "[credential removed]"
REMOVED = "\ue000"  # stands for MARKER while the rules run, so no rule takes the marker for a value


# ---- how a value looks -------------------------------------------------------------------------------------

def entropy(value):
    return -sum((n := value.count(c) / len(value)) * math.log2(n) for c in set(value)) if value else 0.0


def _address_or_path(value):
    return bool(re.match(r"(?:[a-z][a-z0-9+.-]*://|~?/|\.{1,2}/|[A-Za-z]:[\\/])", value, re.I))


def looks_random(value):
    """A generated key: long, mixed, no spaces, not an address, a path, a date or words joined by dashes."""
    if len(value) < 12 or re.search(r"\s", value) or _address_or_path(value):
        return False
    letters, digits = re.search(r"[A-Za-z]", value), re.search(r"\d", value)
    if not letters or (not digits and not (re.search(r"[a-z][A-Z]", value) and len(value) >= 20)):
        return False
    if all(re.fullmatch(r"[a-z]+|[A-Z]+|[A-Z][a-z]+|\d{1,4}|[a-z]{1,8}\d{1,2}[a-z]{0,3}", w) for w in re.split(r"[-_.:/]", value)):
        return False
    return entropy(value) >= 3.0


def looks_chosen(value):
    """Weaker: could be a password somebody typed (Hunter2, s3cret!), and is not an ordinary word."""
    if re.search(r"\s", value) or _address_or_path(value):
        return False
    return len(value) >= 5 and bool(re.search(r"[A-Za-z]", value)) and bool(re.search(r"[\d!@#$%^&*+=?]", value))


# ---- names -------------------------------------------------------------------------------------------------

_PASS = {"password", "assword", "ssword", "userpassword", "passwd", "passphrase", "passcode", "passwort", "contrasena", "contraseña", "pwd", "pass", "pw",
         "userpass", "userpwd", "dbpass", "rootpass", "smtppass", "mailpass", "psk", "storepass", "keypass", "requirepass"}
_OTHER = {"secret", "token", "apikey", "credential", "credentials", "creds", "cred", "sessionid", "sessid", "phpsessid",
          "jsessionid", "secretkey", "accesskey", "privatekey", "accountkey", "authkey", "encryptionkey",
          "signingkey", "sharedkey", "masterkey", "connectionstring", "connstr", "otpauth", "sas", "sharedaccesskey"}
_PLURAL = {"secrets", "tokens", "passwords", "apikeys", "passphrases"}
_ENDS = ("password", "passwd", "passphrase", "secret", "token", "apikey", "secretkey", "accesskey", "privatekey",
         "accountkey", "authkey", "encryptionkey", "sessionid")
_KEY_OF = {"api", "access", "secret", "private", "account", "auth", "authorization", "encryption", "encrypt",
           "decryption", "signing", "signature", "sign", "master", "shared", "hmac", "jwt", "webhook", "app",
           "application", "client", "service", "storage", "db", "database", "admin", "root", "deploy", "session",
           "cipher", "crypt", "crypto", "aes", "ssh", "license", "licence", "recovery", "vault", "function", "unseal"}
_KEY_NOT = {"public", "primary", "foreign", "sort", "partition", "cache", "shortcut", "hot", "idempotency", "object",
            "translation", "react", "row", "group", "unique", "natural", "composite", "registry", "arrow", "pub", "extended"}
# After the word: still the secret itself (DB_PASSWORD_PROD, SECRET_KEY_BASE) ...
_SAME = {"value", "val", "prod", "production", "dev", "development", "staging", "stage", "test", "testing", "live",
         "sandbox", "local", "old", "new", "current", "previous", "prev", "primary", "secondary", "main", "backup",
         "default", "plain", "plaintext", "raw", "text", "string", "str", "b64", "base64", "hex", "base", "enc",
         "encoded", "encrypted", "key", "confirm", "confirmation", "again", "repeat"}
# ... or something about it (TOKEN_URL, password_hint, secretName): only a random-looking value is removed.
_ABOUT = {"url", "uri", "hint", "policy", "count", "name", "names", "type", "length", "len", "expires", "expiry",
          "expiration", "expired", "ttl", "limit", "limits", "field", "label", "path", "file", "filename", "dir", "id",
          "ids", "required", "enabled", "disabled", "endpoint", "budget", "usage", "used", "max", "min", "size",
          "reset", "manager", "placeholder", "error", "strength", "prompt", "cost", "price", "rate", "ref", "arn",
          "version", "provider", "store", "storage", "scope", "scopes", "age", "time", "at", "in", "env", "var",
          "rotation", "status", "valid", "title", "message", "help", "input", "icon", "class", "style", "page",
          "color", "font", "spacing", "encryption", "hasher", "hashers", "validator", "validators", "authentication", "authenticator", "verify", "check",
          "checker", "generator", "rules", "complexity", "lifetime", "timeout", "bucket", "service", "handler", "kind", "algorithm", "alg", "format", "prefix", "suffix", "index", "set", "changed", "updated", "created"}


_FILE = re.compile(r"\.(?:[cm]?[jt]sx?|py|rb|go|rs|java|kt|swift|php|cs|cpp|[ch]|sh|md|txt|json|ya?ml|toml|html?|css|sql|log|png|svg)$", re.I)
# Tokens that are no secret: where a list continues, language-model and parser tokens, a way to cancel.
_PAGING = {"page", "next", "cursor", "continuation", "pagination", "pad", "eos", "bos", "unk", "sep", "cls", "mask", "stop",
           "special", "cancel", "cancellation", "lookahead", "design", "color", "start", "end"}
_STATUS = re.compile(r"(?i)(?:set|unset|missing|present|found|ok|empty|exists|loaded|configured|available|valid|invalid|"
                     r"expired|active|not|unknown|optional|required|needed|same|len|length)[,;:.)]*")


@lru_cache(maxsize=4096)
def name_kind(name):
    """'secret', 'maybe' (unless the value is an ordinary word), 'random' (only a random value), or None."""
    if _FILE.search(name):
        return None
    words = re.findall(r"[A-ZÑ]+(?![a-zñ])|[A-ZÑ]?[a-zñ]+|\d+", name)
    parts = [w.lower() for w in words if not w.isdigit()]
    for i in range(len(parts) - 1, 0, -1):
        if parts[i - 1:i + 1] in (["pass", "word"], ["pass", "phrase"], ["pass", "code"]):
            parts[i - 1:i + 1] = ["".join(parts[i - 1:i + 1])]
    if name.lower() == "_auth":  # .npmrc
        return "secret"
    if not parts:
        return None
    hit = None
    for i, part in enumerate(parts):
        if part == "key":
            before = parts[i - 1] if i else ""
            if before in _KEY_OF or i and any(before.endswith(q) for q in ("api", "secret", "auth")):
                hit = (i, "secret")
            elif before not in _KEY_NOT:
                hit = hit or (i, "random")
        elif part == "token" and i and parts[i - 1] in _PAGING:
            continue
        elif part in _PASS or part in _OTHER or part.endswith(_ENDS):
            hit = (i, "secret")
        elif part in _PLURAL:
            hit = hit or (i, "random")
    if not hit:
        return None
    i, kind = hit
    tail = parts[i + 1:]
    if not tail or kind == "random":
        return kind
    if any(t in _ABOUT for t in tail):
        return "random"
    if all(t in _SAME for t in tail) or name.isupper():
        return kind
    return "maybe"


def _is_password(name):
    last = [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", name)]
    return any(w in _PASS or w.endswith(("password", "passwd", "passphrase")) for w in last)


# Sensitive words start here; text without any of them skips the name layer. Lowercase.
_ROOTS = re.compile(r"pass|ssword|\bpin\b|_auth|p a s s|login|\bauth |admin:|root:|user:|pwd|\bpw\b|_pw|secret|token|key|cred|sess|psk|contrase|connstr|connectionstring|otpauth|sas",
                    re.I)
_QUALIFIED = "|".join(sorted(_KEY_OF, key=len, reverse=True))
_TYPES = r"(?:str|string|String|bytes|text|any|Any|&str|&'static str|SecretStr|Optional\[str\]|str \| None|string \| \w+)"
_NAMED = re.compile(
    r"(?<![\w.$-])(?P<name>(?:(?:" + _QUALIFIED + r")[ ])?[\w.$@-]+)"
    r"(?P<sep>\\?[\"'`]?\]?(?:[ ]\[[^\]\n]{0,40}\](?=:))?[ \t]*(?::[ \t]*" + _TYPES + r"[ \t]*=(?!=)|:=|=>|={1,3}|!==?|\?=|\|\|=|(?<=[ \t])::(?=[ \t])|:(?!:))[ \t]*"
    r"(?:(?<=:)\r?\n[ \t]*)?)", re.I)
_PLAIN = re.compile(
    r"(?i)(?:true|false|none|null|nil|undefined|yes|no|on|off|string|str|text|number|int|integer|bool|boolean|bytes|any|"
    r"object|required|optional|redacted|hidden|n/a|read|write|\$\{\{.*|\$\{[^}]*\}?|\{[\w.]*\}|[\^~<>=v]*\d+(?:\.\d+)+[\w.-]*|your[-_ ]?[\w -]*|<?insert[-_ ][\w -]*|[\w-]*[-_]here|\$\([^)]*\)?|\$\w+|\{\{.*|%\w+%|<[^>]*>?|\*+|•+|x{3,}|\.{3}|…)[;,):>}\]]*(?:\s*\{)?|String!|SecretStr|![\w./-]+[ |]*|\$[A-Za-z_]\w*(?:\[|->|\?->).*|\S*[•*●]{4,}[\"')]?|\S{0,12}(?:\.{3}|…)[\"')]?")
_TRANSLATED = re.compile(r"(?i)[^\d_@#$%^&*=]*(?:password|passwort|passe|contraseña|senha|parola|wachtwoord|kennwort|hasło|пароль|密码|密碼|パスワード|비밀번호|"
                         r"token|secret|key|schlüssel|clave|clé)[^\d_@#$%^&*=]*")
_CODE = re.compile(
    r"(?:(?:await|new|return|typeof)\b|(?:self|this|process|os|env|config|cfg|settings|request|req|response|res|user|args|"
    r"params|options|opts|ctx|context|event|data|props|state|module|secrets|vault|kwargs|var|local|credentials|session)"
    r"(?:\.|\[|\?\.)[A-Za-z_\"']|[A-Za-z_][\w.]*\()")
_PROSE = re.compile(
    r"(?i)\b(?:a|an|the|is|are|was|be|must|should|can|cannot|will|has|have|at|to|for|of|and|or|in|on|with|your|you|it|"
    r"this|that|not|from|when|least|characters|how|why|what|use|used|new|we|they|minimum|maximum|min|max|length|strength|weak|strong|updated|changed|expires?|expired|ago|days|field)\b")
_PREFIX = re.compile(r"(?:[NnbrfuBRFU@$]{1,2})(?=[\"'])")
_QUOTES = ('"""', "'''", '\\"', "\\'", '"', "'", "`")
_NEXT_SETTING = re.compile(r"[;,&][ \t]*[A-Za-z_][\w .-]{0,40}=|[ \t]+(?:export[ \t]+)?[A-Za-z_][\w.-]{0,60}=|[ \t]+#|[ \t]+//")


def _value_end(text, start, whole_line):
    """Where the value beginning at ``start`` ends, and the part of it without quotes."""
    for quote in _QUOTES:
        if text.startswith(quote, start):
            i = start + len(quote)
            while True:
                end = text.find(quote, i)
                if end < 0:  # cut off by the edge of the excerpt: take the line
                    end = text.find("\n", start)
                    end = len(text) if end < 0 else end
                    return end, text[start + len(quote):end]
                if len(quote) == 1 and text[end - 1] == "\\" and text[end - 2:end] != "\\\\":
                    i = end + 1
                    continue
                if quote == "'" and text.startswith("''", end) and end > i and re.match(r"''[^\s,;)\]}]", text[end:end + 3]):
                    i = end + 2  # SQL writes a quote inside a string twice
                    continue
                return end + len(quote), text[start + len(quote):end]
    if whole_line:
        end = text.find("\n", start)
        line = text[start:len(text) if end < 0 else end]
        stop = _NEXT_SETTING.search(line)
        line = (line[:stop.start()] if stop else line).rstrip(" \t\r;,")
        return start + len(line), line
    value = re.compile(r"[^\s,;\"'`&<>]+").match(text, start)
    if not value:
        return start, ""
    found = value[0]
    while found and found[-1] in ")]}" and found.count(found[-1]) > found.count({")": "(", "]": "[", "}": "{"}[found[-1]]):
        found = found[:-1]
    found = found.rstrip(".") if not found.endswith("...") else found
    return start + len(found), found


def _names(text):
    out, pos, at = [], 0, 0
    while match := _NAMED.search(text, at):
        at = match.end()
        name, sep = match["name"], match["sep"]
        kind = name_kind(name)
        if not kind:
            if "\n" in sep:
                at = match.start("sep") + 1
            continue
        start = match.end()
        if prefix := _PREFIX.match(text, start):
            start = prefix.end()
        quoted = text.startswith(_QUOTES, start)
        if block := re.compile(r"[|>][+-]?[ \t]*\n(?P<body>(?:[ \t]+[^\n]*(?:\n|$))+)").match(text, start):  # YAML
            if kind == "secret" and REMOVED not in block["body"]:
                indent = re.match(r"[ \t]*", block["body"])[0]
                out += [text[pos:block.start("body")], indent + REMOVED + ("\n" if block["body"].endswith("\n") else "")]
                pos = at = block.end()
            continue
        line_start = text.rfind("\n", 0, match.start()) + 1
        before = text[line_start:match.start()].strip().lower()
        # NAME=my secret value: a settings line keeps its spaces, as .env and .properties files do.
        whole = "\n" not in sep and not quoted and (
            (before in ("", "export", "set", "env", "setx", "$env:", "-", "#", "//") and ("=" in sep or re.search(r"[_.]", name)))
            or text[line_start:match.start()].rstrip().endswith(";"))
        end, value = _value_end(text, start, whole)
        opening = text[match.start() - 1:match.start()]
        if not quoted and opening and opening in "\"'`" and sep.strip() == "=":  # "MSSQL_SA_PASSWORD=a b(c)"
            line = text[start:].split("\n", 1)[0]
            if opening in line:
                end, value = start + line.index(opening), line[:line.index(opening)]
        if not quoted and "=" in sep and (braced := re.compile(r"\{(?:[^{}\n]|\}\})*\}(?:\}[^{}\n]*\})?[^\s,;]*").match(text, start)) \
                and _is_password(name) and not _PLAIN.fullmatch(braced[0]):  # ODBC: Pwd={a;b}
            out += [text[pos:start], REMOVED]
            pos = at = braced.end()
            continue
        if not quoted and ":" in sep and "\n" not in sep and _is_password(name) and value and not whole:
            line = text[start:].split("\n", 1)[0].rstrip()  # Wi-Fi password: Rainy Tuesdays 88
            if 2 <= len(line.split()) <= 6 and re.fullmatch(r"[\w '-]+", line) and re.search(r"\d\W*$", line) and not _PROSE.search(line):
                end, value = start + len(line), line
        if whole and " " in value and _CODE.match(value):
            continue
        bare = value.strip()
        mark = text[start:start + 1]
        if not quoted and (len(bare) < 4 and not _is_password(name)
                           or not name.isupper() and (before or sep[0] == " ")
                           and re.fullmatch(r"[A-Za-z_.]+", bare) and name_kind(bare) == "secret"):
            continue  # api_key=k, password=db_password: a variable
        if quoted and sep[0] not in "\\\"'`" and mark in "\"'`" and text[line_start:match.start()].rstrip("^(").endswith(mark):
            continue  # grep '^API_KEY=' file: that quote closes the pattern
        if quoted and not re.search(r"\w", bare) and not (_is_password(name) and len(bare) > 3):
            continue
        if not quoted and re.search(r"[!=]==?\s*$", sep):
            continue  # comparing two names
        if not quoted and re.match(r"[^ \t]*=[ \t]+$", sep) and not looks_chosen(bare.split()[0] if bare.split() else ""):
            continue  # API_KEY= followed by a remark
        if not quoted and not _is_password(name) and _STATUS.match(bare) and _STATUS.fullmatch(bare.split()[0]):
            continue  # API_KEY: set (108 chars)
        if not bare or bare.startswith(REMOVED) or _PLAIN.fullmatch(bare) \
                or not quoted and ":" in sep and re.fullmatch(r"\w+[;,)]+", bare.split()[0]) and _PLAIN.fullmatch(bare.split()[0]):
            continue
        if text[max(0, match.start() - 2):match.start()] == "${" and ":-" not in text[match.start():start + 2]:
            continue
        if ("=" not in sep or quoted) and (" " in bare or bare[:1].isupper()) and _TRANSLATED.fullmatch(bare) and not (
                re.search(r"[a-z][A-Z]", bare)):
            continue  # "password": "Passwort", a translation or a label
        if not quoted and "=" not in sep and _TRANSLATED.fullmatch(text[start:].split("\n", 1)[0].strip()) and not re.search(r"[a-z][A-Z]", bare):
            continue
        if name.startswith("--") and "=" not in sep:
            continue  # a CSS variable
        if not quoted and not (name.isupper() and sep == "=" and not bare.endswith(")")) and (_CODE.match(bare) or bare[0] in "([{" or "::" in bare):
            continue
        if re.fullmatch(r"\[[A-Za-z_]+\]|<\|?[\w ]+\|?>", bare) or re.fullmatch(r"[A-Za-z]+Token", bare):
            continue
        if "\n" in sep:
            line = text[start:].split("\n", 1)[0].strip()
            if not quoted and (line != bare or not looks_chosen(bare)):
                at = match.start("sep") + 1
                continue
        if _is_password(name):
            if bare.isdigit() and len(bare) < 4 or re.fullmatch(r"(?:old)?pwd", name, re.I) and _address_or_path(bare):
                continue
            if name.lower() in ("pass", "pw") and not quoted and sep != "=" and not looks_chosen(bare) \
                    and (name == "PASS" or not re.search(r"[a-z][A-Z]", bare)):
                continue
        elif bare.isdigit() and len(bare) < 8:
            continue
        if name.lower() == "key" and not re.fullmatch(r"[0-9a-f]{32,}|[\w+/=-]{36,}", bare):
            continue
        if kind == "random" and not looks_random(bare) or kind == "maybe" and not (looks_chosen(bare) or looks_random(bare)):
            continue
        if not quoted and ":" in sep and not looks_chosen(bare):  # "Password: must be at least 8 characters"
            rest = text[start:].split("\n", 1)[0]
            if " " in rest.strip() and _PROSE.search(rest):
                continue
        if _address_or_path(bare) and not looks_random(bare) and kind != "secret":
            continue
        if not _is_password(name) and _address_or_path(bare):
            continue  # an address: its own secrets are handled by the context layer
        out += [text[pos:start], REMOVED]
        pos = at = max(end, start)
    return "".join(out) + text[pos:] if out else text


def looks_typed(value):
    """In running text, where most words are just words: letters with a digit, a symbol or a capital inside."""
    if len(value) < 5 or re.search(r"\s", value) or _address_or_path(value) or re.search(r"[=(\[{]", value) \
            or _PLAIN.fullmatch(value) or _STATUS.fullmatch(value) or name_kind(value) or _FILE.search(value):
        return False
    if re.fullmatch(r"[A-Za-z]+['’][A-Za-z]+|[A-Za-z]+(?:[-/][A-Za-z]+)*|[\d.,:%$/-]+|v?\d[\d.]*[a-z]{0,3}", value):
        return bool(re.fullmatch(r"[a-z]+(?:[A-Z][a-z]+)+", value))
    return bool(re.search(r"[A-Za-z]", value) and re.search(r"\d|[!@#$%^&*+?_<>~]", value))


_LABEL = (r"(?:pass[ _-]?(?:word|phrase|code|wd)|passwd|pwd|pw|pass|secret|token|creds?|"
          r"(?:api|access|secret|private|encryption|license)[ _-]?key|apikey)")
_LINK = r"(?:['’]s|,?[ ](?:it|that)(?:['’]s|[ ]is)(?:[ ]now)?|[ ]-(?=[ ])|[ ](?:is|was|to)(?:[ ](?:now|still|just|currently|set to))?(?:[ ]*:)?)"
_PAIR = re.compile(r"(?i)\b(?:creds?|credentials|login|log in)\b[^\n]{0,60}?[:\s][ ]*[\w.@-]{2,60}[ ]*[/|][ ]*(?P<value>[^\s/|]{5,100})")
_CHANGED = re.compile(r"(?i)\b(?P<head>" + _LABEL + r"[ ]from[ ])(?P<value>\S{4,100})(?P<mid>[ ]to[ ])(?P<next>\S{4,100})")
_SPOKEN = [  # each with <value>: "root pw on that server is still X", "use X as the password"
    re.compile(r"(?i)\b" + _LABEL + r"(?:[ ][\w'’-]+){0,5}?" + _LINK + r"[ \t*_]{1,4}(?P<value>[\"'`][^\"'`\n]{4,200}[\"'`]|[^\s\"'`]{5,200})"),
    re.compile(r"(?i)\b" + _LABEL + r"(?:[ ][\w'’-]+){0,5}?[ ]*(?:=|:|→|->|=>)[ \t*_]{1,4}(?P<value>[\"'`][^\"'`\n]{4,200}[\"'`]|[^\s\"'`]{5,200})"),
    re.compile(r"(?i)\bunseal key[ ]?\d*:[ ]*(?P<value>\S{20,})"),
    re.compile(r"(?i)\b" + _LABEL + r"[*_]{0,2}:[*_]{0,2}[ ]+(?P<value>[\"'`][^\"'`\n]{4,200}[\"'`]|[^\s\"'`]{5,200})"),
    re.compile(r"(?i)\b" + _LABEL + r"[ ]+(?P<value>[\"'`]?[^\s\"'`]{5,200}[\"'`]?)"),
    re.compile(r"(?i)(?<!\S)(?P<value>[\"'`]?[^\s\"'`]{5,200}[\"'`]?)[ ](?:as|is|for)[ ](?:the|my|your|our|a|its)?[ ]?(?:\w+[ ])?" + _LABEL + r"\b"),
    re.compile(r"(?i)(?:^|(?<=\s))(?:admin|root|user|test|guest|postgres|demo|deploy|administrator|sa):(?P<value>[^\s:/\"'`]{5,100})(?=\s|$)", re.M),
    re.compile(r"(?i)\btemporary password\b[^\n]{0,80}?:[ ](?P<value>\S{6,})"),
]
_PIN = re.compile(r"\b(?:PIN|passcode|Passcode)(?![ ]?code)(?:[ ][\w'’-]+){0,5}?(?:[ ]is|:|[ ]=)[ ]*(?P<value>\d{4,8})\b")
_PHRASE = re.compile(r"(?i)\b(?:seed|recovery|secret|backup|mnemonic)[ ](?:phrase|words)\b(?:[^\n]{0,60}\n|[^\n\w]{0,5})\s*(?P<value>(?:\d{1,2}[.)][ ])?[a-z]{3,8}(?:[\s,]+(?:\d{1,2}[.)][ ])?[a-z]{3,8}){11,23})\b")
_CODES = re.compile(r"(?i)\b(?P<head>(?:recovery|backup|one[- ]time|scratch)[ ]codes?\b[^\n]{0,60}\n)(?P<value>(?:[ \t]*(?:[-*•]|\d{1,2}[.)])?[ \t]*[a-z0-9]{4,10}(?:[- ][a-z0-9]{4,10}){0,3}[ \t]*(?:\n|$))+)")


def _spoken(text):
    def one(match):
        value = match["value"]
        bare = value.strip("\"'`*").rstrip(".,;:!?)") if value[-1:] != "!" else value.strip("\"'`*")
        if re.match(r"PASS\b(?![ ]*=)|(?i:pass|pw)[ ]+[\"'`]?" + re.escape(bare), match[0]):
            return match[0]  # a test run
        if REMOVED in bare or _PLAIN.fullmatch(bare) or _CODE.match(bare) or re.search(r"[(){}]{1}", bare) and re.search(r"\w\(|[{}]", bare):
            return match[0]
        words = re.fullmatch(r"(?:[A-Z][a-z]+){2,}|[A-Z][a-z]+(?:-[A-Z][a-z]+)+", bare) and len(bare) >= 10 and re.match(r"(?i)pass|pw", match[0])
        if not (words or looks_typed(bare) or looks_random(bare) or (
                value[0] in "\"'`" and " " in bare and re.search(r"(?i)(?:is|:|=)[\s*]*$", text[:match.start("value")])
                and len(bare.split()) >= 3)):
            return match[0]
        return match[0].replace(value, value.replace(bare, REMOVED, 1), 1)
    text = _CHANGED.sub(lambda m: m["head"] + REMOVED + m["mid"] + REMOVED if looks_typed(m["value"]) and looks_typed(m["next"].rstrip(".,"))
                        else m[0], text)
    text = _PAIR.sub(one, text)
    for pattern in _SPOKEN:
        text = pattern.sub(one, text)
    text = _PIN.sub(_group, text)
    return text


# ---- layout: the label and the value apart from each other -------------------------------------------------

def is_label(line):
    """A line that only names a secret: ``Password``, ``Client secret:``, ``Your API key``."""
    line = line.strip(" \t*#:|>").strip()
    words = line.split()
    return bool(0 < len(words) <= 4 and re.fullmatch(r"[A-Za-z][\w' -]*", line)
                and name_kind(" ".join(words[-2:]).replace(" ", "_")) == "secret")


def lone_value(line):
    """A line that is one typed or generated value and nothing else."""
    bare = line.strip().strip("\"'`")
    return bare if bare and " " not in bare and not re.match(r"[\w.-]+[=:]", bare) and (looks_typed(bare) or looks_random(bare)) else None


def _layout(text):
    lines = text.split("\n")
    if len(lines) < 2:
        return text
    columns, table = None, None
    for i, line in enumerate(lines):
        if i and (value := lone_value(line)) and REMOVED not in line:
            above = lines[i - 1]
            command = re.match(r"\s*(?:[$%#>❯]|PS .*>|\w+@[^$#]*[$#])[ ]", above)
            named = above.rstrip().endswith(":") and re.search(r"(?i)\b" + _LABEL + r"\b", above)
            near = [a for a in lines[max(0, i - 4):i] if re.search(r"(?i)\b" + _LABEL + r"s?\b", a)]
            if near and looks_random(value) and len(value) >= 32 or looks_random(value) and any(
                    name_kind(w) == "secret" for w in re.findall(r"[\w-]+", above)):
                lines[i] = line.replace(value, REMOVED, 1)
                continue
            if is_label(above) or named or command and any(name_kind(w) == "secret" for w in re.findall(r"[\w-]+", above)):
                lines[i] = line.replace(value, REMOVED, 1)
                continue
        answer = i and re.fullmatch(r"[\w .]{1,30}:[ ](\S{5,100})", line.strip())
        if answer and looks_typed(answer[1]) and re.search(r"(?i)\bpass(?:word|phrase|code)\b[^\n]*\?\s*$", lines[i - 1]):
            lines[i] = line.replace(answer[1], REMOVED)
            continue
        # A table: | user | password |, or the header of an exported list: name,url,username,password
        mark = next((m for m in ("|", "\t", ",", ";") if m in line), None)
        if mark and not columns and table != (mark, line.count(mark)):
            table = (mark, line.count(mark))
            cells = [c.strip().strip("\"'") for c in line.split(mark)]
            if len(cells) > 1 and all(re.fullmatch(r"[A-Za-z_][\w ]{0,30}|", c) for c in cells):
                wanted = [n for n, c in enumerate(cells) if c and name_kind(c.replace(" ", "_")) == "secret"]
                if wanted and i + 1 < len(lines):
                    columns = (mark, wanted, len(cells))
                    continue
        if not mark and not re.fullmatch(r"[\s|+:=-]+", line):
            table = None
        if columns:
            cells = line.split(columns[0])
            if re.fullmatch(r"[\s|+:=-]+", line):
                continue
            if len(cells) != columns[2]:
                columns = None
                continue
            for n in columns[1]:
                cell = cells[n].strip()
                if cell.strip("\"'") and REMOVED not in cell and not _PLAIN.fullmatch(cell) and not re.fullmatch(
                        r"(?i)(?:var)?char.*|text|not null|\(?null\)?", cell):
                    cells[n] = cells[n].replace(cell, REMOVED, 1)
            lines[i] = columns[0].join(cells)
    return "\n".join(lines)


# ---- context -----------------------------------------------------------------------------------------------

_URL = re.compile(r"(?P<head>\b[A-Za-z][A-Za-z0-9+.-]{1,30}://)(?P<login>[^\s\"'`<>]+)")


def _url(match):
    """The login part of an address ends at the last @ before the host; passwords may hold / : and @."""
    rest = match["login"]
    nested = rest.find("://")
    tail = ""
    if nested > 0:  # two addresses run together
        cut = max(rest.rfind(c, 0, nested) for c in ",;|=")
        rest, tail = (rest[:cut], rest[cut:]) if cut > 0 else (rest, "")
    query = re.search(r"[?#]", rest)
    limit = query.start() if query and "@" not in rest[query.start():] else len(rest)
    at = rest.rfind("@", 0, limit)
    if at > 0:
        login, host = rest[:at], rest[at:]
        user, colon, password = login.partition(":")
        if re.match(r"@[\w.\[-]", host) and "/" not in user and not user.startswith("["):
            if colon and password and not re.match(r"\d{1,5}(?:/|$)", password) and not _PLAIN.fullmatch(password) \
                    and not password.startswith(REMOVED):
                rest = user + ":" + REMOVED + host
            elif not colon and looks_random(user) and len(user) >= 20:
                rest = REMOVED + host
    if tail:
        tail = _URL.sub(_url, tail)
    return match["head"] + rest + tail


def _basic(match):
    """``Basic`` is also a plain word: only a value that decodes to user:password is a login."""
    try:
        raw = base64.b64decode(match["value"] + "=" * (-len(match["value"]) % 4), validate=True)
        return match["head"] + REMOVED if b":" in raw and raw.decode().isprintable() else match[0]
    except (binascii.Error, ValueError):
        return match[0]


def _bearer(match):
    return match["head"] + REMOVED if looks_random(match["value"]) or len(match["value"]) >= 32 else match[0]


def _group(match):
    """Replace only the named part."""
    value = match["value"]
    if value.startswith(REMOVED) or _PLAIN.fullmatch(value.strip("\"'")):
        return match[0]
    a, b = match.start("value") - match.start(), match.end("value") - match.start()
    return match[0][:a] + REMOVED + match[0][b:]


def _either(match):
    """As _group, for patterns that find the value quoted or bare."""
    name = next((g for g, v in match.groupdict().items() if v), None)
    if not name or match[name].startswith((REMOVED, "$")) or _PLAIN.fullmatch(match[name]):
        return match[0]
    a, b = match.start(name) - match.start(), match.end(name) - match.start()
    return match[0][:a] + REMOVED + match[0][b:]


def _call(match):
    """f("DB_PASSWORD", "value"): a name and its value side by side as arguments."""
    value = match["value"]
    if name_kind(match["name"].strip("#.[]")) != "secret" or name_kind(value) or not (
            looks_typed(value) or looks_random(value) or " " in value and re.search(r"\d", value)):
        return match[0]
    return _group(match)


def _named_space(match):
    """NAME value, as Dockerfiles, #define and Gradle write it."""
    value = match["value"].strip("\"'")
    kind = name_kind(match["name"])
    setting = re.search(r"_|[a-z][A-Z]", match["name"])
    quoted = match["value"][0] in "\"'"
    if kind != "secret" or name_kind(value) or _PLAIN.fullmatch(value) or _CODE.match(value) or not (
            looks_random(value) or setting and (looks_typed(value.rstrip(".,;:!?")) or quoted and looks_typed(value.replace(" ", ""))
                                                or quoted and " " not in value and re.search(r"[a-z][A-Z]", value))):
        return match[0]
    return _group(match)


def _list(match):
    if name_kind(match["name"]) not in ("secret", "random"):
        return match[0]
    if match["value"][0] == "{" and not re.search(r"[\"']", match["value"]):  # secrets: {db: value, region: eu}
        return match["head"] + re.sub(r"(:[ ]*)([^\s,{}]{5,})", lambda m: m[1] + REMOVED if looks_typed(m[2]) or looks_random(m[2]) else m[0],
                                      match["value"])
    strict = not _is_password(match["name"].rstrip("s"))
    return match["head"] + re.sub(r"([\"'])([^\"'\n]{4,})\1", lambda m: m[0] if strict and not looks_typed(m[2])
                                  and not looks_random(m[2]) or REMOVED in m[2] else m[1] + REMOVED + m[1], match["value"])


def _cookies(match):
    return match["head"] + re.sub(r"(=)(\"[^\"]*\"|[^;\s]+)", r"\1" + REMOVED, match["value"]) \
        if match["head"].lower().startswith("cookie") else match["head"] + re.sub(r"=(\"[^\"]*\"|[^;\s]+)", "=" + REMOVED, match["value"], count=1)


def _xml(match):
    return _group(match) if name_kind(match["name"]) == "secret" else match[0]


_ARG = r"(?P<value>\"[^\"\n]+\"|'[^'\n]+'|[^\s\"'|;&]+)"
_LINE = r"[^\n|;&]{0,300}?"
_FLAG_NAME = r"[\w-]{0,40}(?:pass(?:word|wd|phrase)?|secret|token|api-?key|(?:access|private|secret|account|auth|encryption)-key|credentials?)"
# (words that must be present, pattern, how to replace)
_CONTEXT = [
    (("://",), _URL, _url),
    (("@tcp(", "@unix("), re.compile(r"\b[\w.-]+:(?P<value>[^\s/\"']+)@(?:tcp|unix)\("), _group),
    (("authorization",), re.compile(
        r"(?i)\b(?:proxy-)?authorization[\"']?[ \t]*[:=][ \t]*[\"']?(?P<value>(?!\ue000|\$|\{|<|[\w.]+\()"
        r"(?:(?:basic|bearer|token|digest|apikey|api-key|aws4-hmac-sha256|negotiate|ntlm|hmac|key)[ \t]+(?![$<{%\[*.]|(?i:your|my|the|token|xxx))[^\s\"'][^\n\"']*|"
        r"[A-Za-z][\w-]{0,30}[ \t]+(?=[^\s\"']*\d)[^\s\"'$<{(]{12,}|(?=[^\s\"']*\d)[^\s\"']{12,}))"), _group),
    (("basic ",), re.compile(r"(?i)(?P<head>\bbasic[ \t]+)(?P<value>[A-Za-z0-9+/_-]{6,}={0,2})(?![A-Za-z0-9+/=])"), _basic),
    (("bearer ",), re.compile(r"(?i)(?P<head>\bbearer[ \t]+)(?P<value>[A-Za-z0-9._~+/=-]{12,})"), _bearer),
    (("cookie",), re.compile(r"(?i)(?P<head>\b(?:cookie|set-cookie)[\"']?:[ \t]*[\"']?)(?P<value>[\w.%-]+=[^\n\"']*)"), _cookies),
    (("login", "password"), re.compile(r"(?i)\blogin[ \t\n]+\S+[ \t\n]+password[ \t]+(?P<value>[^\s]+)"), _group),
    (("machine ",), re.compile(r"(?i)\bmachine[ \t]+\S+[\s\S]{0,200}?\bpassword[ \t]+(?P<value>[^\s]+)"), _group),
    (("curl", "http", "wget"), re.compile(
        r"\b(?:curl|https?|wget|xh)\b" + _LINE + r"[ \t](?:-u|--user|--proxy-user|-U|-a|--auth)(?:=|[ \t]*)(?:[\"'][^:\"'/\n]*:(?P<value>(?!//)[^\"'\n]+)(?=[\"'])|[^\s:\"'/]*:(?P<bare>(?!//)[^\s\"']+))"), _either),
    (("mysql", "mariadb"), re.compile(r"\b(?:mysql\w*|mariadb[\w-]*)\b" + _LINE + r"[ \t]-p(?P<value>\"[^\"\n]+\"|'[^'\n]+'|[^\s\"'|;&]+)"), _group),
    (("sshpass",), re.compile(r"\bsshpass[ \t]+-p[ \t]*" + _ARG), _group),
    (("redis-cli",), re.compile(r"\bredis-cli\b" + _LINE + r"[ \t]-a[ \t]+" + _ARG), _group),
    ((" login", "mongo", "psql", "sqlcmd", "net use", "ldap", "smbclient", "zip ", "7z "), re.compile(
        r"\b(?:(?:docker|podman|helm|az|oc|nerdctl|buildah|skopeo)\b[^\n|;&]{0,80}?\blogin|mongo\w*|sqlcmd|ldap\w+)\b"
        + _LINE + r"[ \t]-(?:p|P|w)[ \t]+(?!-)" + _ARG), _group),
    (("zip ",), re.compile(r"\b(?:un)?zip\b" + _LINE + r"[ \t]-P[ \t]+(?!-)" + _ARG), _group),
    (("7z ", "smbclient"), re.compile(r"(?:\b7z\b" + _LINE + r"[ \t]-p|\bsmbclient\b" + _LINE + r"%)(?P<value>[^\s\"'|;&]+)"), _group),
    ((" -",), re.compile(r"(?i)(?<![\w-])--?" + _FLAG_NAME + r"(?![\w-])[ \t]+(?!-)" + _ARG), None),
    (("identified by", "password '", "password \"", "password=", "set password"), re.compile(
        r"(?i)\b(?:identified(?:[ \t]+with[ \t]+\S+)?[ \t]+(?:by|as)|(?:encrypted[ \t]+)?password(?:[ \t]+for[ \t]+\S+[ \t]*=)?)[ \t]+"
        r"(?P<value>'[^'\n]+'|\"[^\"\n]+\")"), _group),
    (("requirepass", "masterauth"), re.compile(r"\b(?:requirepass|masterauth)[ \t]+(?P<value>\S+)"), _group),
    (("pass:",), re.compile(r"-pass(?:in|out)?[ \t]+pass:" + _ARG), _group),
    (("</",), re.compile(r"<(?P<name>[A-Za-z][\w.:-]*)(?:[ \t][^<>]*)?>[ \t]*(?P<value>[^<>\n]+?)[ \t]*</"), _xml),
    (("value",), re.compile(
        r"(?i)[\"']?\b(?:name|key|variable)[\"']?[ \t]*[:=][ \t]*[\"']?(?P<name>[\w.-]+)[\"']?[\s,}]{1,40}(?:-[ \t]*)?[\"']?(?:\w*value)[\"']?"
        r"[ \t]*[:=][ \t]*[\"']?(?P<value>[^\s\"',}]+)"), _xml),
    (("==", "!="), re.compile(r"(?P<value>\"[^\"\s]{4,200}\"|'[^'\s]{4,200}')[ \t]*[!=]==?[ \t]*(?P<name>[A-Za-z_][\w.]*)"), _xml),
    (("','", "', '", '","', '", "', "',", '",'), re.compile(
        r"\([ \t]*[\"'`](?P<name>[#.\w-]{3,60})[\"'`][ \t]*,[ \t]*[\"'`](?P<value>[^\"'`\n]{4,300})[\"'`]"), _call),
    (('"-', "'-"), re.compile(r"(?i)[\"']--?" + _FLAG_NAME + r"[\"'][ \t]*,\s*[\"'](?P<value>[^\"'\n]+)[\"']"), _group),
    (("userpwd",), re.compile(r"(?i)userpwd[\"']?[ ]*,[ ]*[\"'][^:\"']*:(?P<value>[^\"'\n]+)"), _group),
    (("auth ",), re.compile(r"(?m)^(?:\S+>[ ])?AUTH[ ]+(?:\w+[ ]+)?(?P<value>\S+)$"), _group),
    (("appid=", "key=", "auth=", "apikey="), re.compile(r"(?i)[?&](?:appid|key|auth|apikey|api_key)=(?P<value>[\w-]{20,})"), _group),
    (("connect", "create_user", "create_superuser", "login(", "credential", "auth(", "wifi.begin", "pdo("), re.compile(  # f(..., "user", "password")
        r"(?i)(?:\bgetConnection|\bcreate_(?:super)?user|\w*_connect|\bPDO|\bsql\.connect)\((?:[^()\"'\n]*(?:\"[^\"\n]*\"|'[^'\n]*')[ \t]*,){2}[ \t]*[\"'](?P<value>[^\"'\n]{3,})[\"']"), _group),
    (("auth=", "auth ="), re.compile(r"\bauth[ ]?=[ ]?\([ ]*(?:\"[^\"\n]*\"|'[^'\n]*'|[\w.]+)[ ]*,[ ]*[\"'](?P<value>[^\"'\n]{3,})[\"']"), _group),
    (("jwt.", "hmac", "createcipher"), re.compile(
        r"(?i)\b(?:jwt\.(?:sign|verify|encode|decode)\([^\"'\n]*(?:\{[^}\n]*\})?[^\"'\n]*,[ ]*|hmac\.new\([ ]*|createHmac\([ ]*[\"'][\w-]+[\"'][ ]*,[ ]*)b?[\"'](?P<value>[^\"'\n]{4,})[\"']"), _group),
    ((".type(", ".fill(", "send_keys(", "sendkeys("), re.compile(
        r"(?i)(?:pass|secret|token|pwd)[^\n()]{0,40}[\"']?\)+\.(?:type|fill|send_?keys|setvalue)\([ ]*[\"'](?P<value>[^\"'\n]{4,})[\"']"), _group),
    (("||", "??", " or ", ":-", "get("), re.compile(
        r"(?P<name>[A-Za-z_][\w]*)[\"']?[\])]*[ ]*(?:\|\||\?\?|\bor\b)[ ]*[\"'`](?P<value>[^\"'`\n]{4,})[\"'`]"), _xml),
    ((":-",), re.compile(r"\$\{(?P<name>\w+):?-(?P<value>[^}$\s]{3,})\}"), _xml),
    (('("', "('"), re.compile(
        r"(?P<name>[A-Za-z_]\w*)[ ]*(?::[ ]*\w+[ ]*)?=[ ]*(?:new[ ]+)?(?![\w:.]*(?:env|get|input|prompt|read|find|query|select)\w*\()[\w:.]+\([ ]*[\"'](?P<value>[^\"'\n]{8,})[\"'][ ]*\)"), _call),
    (("variable ",), re.compile(r"\bvariable[ ]+\"(?P<name>[\w-]+)\"[ ]*\{[^{}]{0,400}?\bdefault[ ]*=[ ]*\"(?P<value>[^\"\n]{3,})\""), _xml),
    (('name="', 'key="', "name='"), re.compile(r"\b(?:name|key)=[\"'](?P<name>[\w.-]+)[\"'][^<>]{0,80}>(?P<value>[^<>\n]{3,})</"), _xml),
    (('"auth"', "'auth'"), re.compile(r"(?P<head>[\"']auth[\"'][ ]*:[ ]*[\"'])(?P<value>[A-Za-z0-9+/_-]{6,}={0,2})(?=[\"'])"), _basic),
    ((":thin:", ":oci:"), re.compile(r"(?i):(?:thin|oci\d?):[^\s/@]+/(?P<value>[^\s@]+)@"), _group),
    (("code=",), re.compile(r"(?i)[?&]code=(?P<value>[\w%/.~-]{16,})"), _group),
    ((":5432:", ":3306:", ":*:", "*:"), re.compile(r"(?m)^[\w.*-]+:(?:\d{2,5}|\*):[^\s:]+:[^\s:]+:(?P<value>\S+)$"), _group),
    (("openssl",), re.compile(r"\bopenssl[ ]+(?:enc|aes|des)\S*" + _LINE + r"[ ]-k[ ]+(?!-)" + _ARG), _group),
    (("bcp ", "mosquitto", "isql", "tsql", "osql"), re.compile(r"\b(?:bcp|mosquitto_\w+|isql|tsql|osql)\b" + _LINE + r"[ ]-P[ ]*" + _ARG), _group),
    (("twine", "ftp", "vncviewer", "crackmapexec", "sshuttle"), re.compile(r"\b(?:twine|lftp|ncftp\w*)\b" + _LINE + r"[ ]-p[ ]+(?!-)" + _ARG), _group),
    (("net use", "net user"), re.compile(r"(?i)\bnet[ ]+(?:use[ ]+(?:\w:|\*)?[ ]*\\\\\S+|user[ ]+[\w.-]+)[ ]+(?![/*])" + _ARG), _group),
    (("/pass", "/p:"), re.compile(r"(?i)[ ]/(?:p|pass|password):" + _ARG), _group),
    (("rabbitmqctl",), re.compile(r"\brabbitmqctl[ ]+(?:add_user|change_password|authenticate_user)[ ]+\S+[ ]+" + _ARG), _group),
    (("htpasswd",), re.compile(r"\bhtpasswd[ ]+(?:-\w*b\w*[ ]+)(?:-\w+[ ]+)*(?:\S+[ ]+)??\S+[ ]+(?P<value>[^\s\"'|;&]+)[ ]*$", re.M), _group),
    (("chpasswd",), re.compile(r"\becho[ ]+[\"']?[\w.-]+:(?P<value>[^\"'\n|]+?)[\"']?[ ]*\|[^\n]*chpasswd"), _group),
    (("secret set", "secrets put", "secret put", "config set", "config:set"), re.compile(
        r"(?i)\b(?:gh[ ]+secret[ ]+set\b[^\n]*?(?:--body|-b)[ =]+|config[ ]+set[ ]+(?:--\w+[ ]+)*[\w:.-]*(?:pass|secret|token|key)\w*[ ]+)(?!-)" + _ARG), _group),
    (("password-command",), re.compile(r"--password-command[ =]+[\"']?(?:echo|printf)[ ]+(?P<value>[^\s\"']+)"), _group),
    (("login(", "credential", "auth(", "wifi.begin", "passwordauthentication("), re.compile(
        r"(?i)(?:\.login|\w*Credentials?|\w*BasicAuth|\w*\bauth|WiFi\.begin|PasswordAuthentication)\([ \t]*(?:\"[^\"\n]*\"|'[^'\n]*'|[\w.]+)[ \t]*,"
        r"[ \t]*[\"'](?P<value>[^\"'\n]{3,})[\"']"), _group),
    (("password(", "pgp_sym", "aes_encrypt", "aes_decrypt", "crypt("), re.compile(
        r"(?i)(?:\bpassword\([ \t]*|\b(?:pgp_sym_\w+|aes_(?:en|de)crypt|crypt)\([^()\n]*,[ \t]*)'(?P<value>[^'\n]+)'?"), _group),
    (("define", "env ", "arg ", "pass", "secret", "token", "key"), re.compile(
        r"(?<![\w$-])(?=[\w.-]{0,80}?(?i:pass|secret|token|key|cred|pwd))(?P<name>[A-Za-z_][\w.-]{3,80})[ \t]+(?P<value>\"[^\"\n]{4,}\"|'[^'\n]{4,}'|[^\s\"'`=:(){}<>,;|&]{6,})"), _named_space),
    (("passwords", "secrets", "tokens", "keys"), re.compile(
        r"(?i)(?P<head>\b(?P<name>[\w.-]*(?:passwords|secrets|tokens|keys))[\"']?[ \t]*[:=][^\n\[{(]{0,30}(?:\[\][ ]*)?)(?P<value>[\[{(][^\]})]{0,2000}[\]})])"), _list),
    (("stdin", "<<<", "sudo -s"), re.compile(
        r"\b(?:echo|printf)[ \t]+(?:-n[ \t]+)?" + _ARG + r"[ \t]*\|[^\n]*(?:stdin|sudo[ \t]+-S)"), _group),
    (("<<<",), re.compile(r"(?i)\bread\b[^\n]*\b\w*(?:pass|secret|token|pw)\w*[ \t]*<<<[ \t]*" + _ARG), _group),
    (("rar ",), re.compile(r"\b(?:un)?rar\b" + _LINE + r"[ \t]-h?p(?P<value>[^\s\"'-][^\s\"']*)"), _group),
    (("sqlplus", "rman", "expdp", "impdp"), re.compile(r"(?i)\b(?:sqlplus|rman|expdp|impdp)\b" + _LINE + r"[ \t]\w+/(?P<value>[^\s@/\"']+)"), _group),
    (("-password",), re.compile(r"\bsecurity[ \t]+\w+-\w+-password\b" + _LINE + r"[ \t]-w[ \t]+(?!-)" + _ARG), _group),
    (("p a s s",), re.compile(r"(?i)\bp a s s w o r d[ \t]*[:=][ \t]*(?P<value>\S+)"), _group),
    (("<string>", "</"), re.compile(
        r"<(?P<tag>\w+)>(?P<name>[\w .-]+)</(?P=tag)>\s*<\w+[^<>]*>(?P<value>[^<>\n]+)</"), _xml),
    (("webhook.office.com", "logic.azure.com"), re.compile(r"(?i)webhook\.office\.com/webhookb2/[^/\s]+/IncomingWebhook/(?P<value>[\w/-]{20,})"), _group),
    (("webhook", "hooks.", "discord"), re.compile(
        r"(?i)https?://(?:hooks\.slack\.com/(?:services|workflows|triggers)|(?:\w+\.)?discord(?:app)?\.com/api(?:/v\d+)?/webhooks)/(?P<value>[\w/+-]{20,})"), _group),
    (("sig=", "signature="), re.compile(r"(?i)[?&;](?:sig|x-amz-signature|x-goog-signature|signature)=(?P<value>[\w%+/=~-]{16,})"), _group),
    (("$",), re.compile(r"(?P<value>\$(?:1|apr1|2[abxy]|5|6|y|argon2(?:id?|d)|scrypt)\$[^\s:\"']{20,})"), _group),
]
_FLAG_PLAIN = re.compile(r"(?i)(?:the|a|an|and|or|is|to|for|in|from|flag|option|with|stdin|-.*)")
_OWN = re.compile(  # shapes gitleaks leaves out or asks more of than a privacy rule should
    r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?(?:-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----|\Z)"
    r"|\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|A(?:KIA|SIA)[0-9A-Z]{16}"
    r"|(?:[sr]k|whsec)_(?:live_|test_)?[A-Za-z0-9]{16,}|xox[abeoprs]-[A-Za-z0-9-]{10,}|xapp-[A-Za-z0-9-]{20,}|AIza[0-9A-Za-z_-]{35}|ya29\.[\w-]{20,}"
    r"|gl(?:pat|dt|rt|cbt|ptt|soat|ft)-[A-Za-z0-9_-]{20,}|eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"
    r"|hf_[A-Za-z0-9]{30,}|sb[a-z]_[A-Za-z0-9_]{30,}|sb_secret_[\w-]{20,}|npm_[A-Za-z0-9]{36}|pypi-[A-Za-z0-9_-]{50,}|re_[A-Za-z0-9]{8}_[A-Za-z0-9]{16,}"
    r"|do[oprt]_v1_[a-f0-9]{64}|shp(?:at|ss|ca|pa)_[a-fA-F0-9]{32}|SG\.[\w-]{16,}\.[\w-]{16,}|AGE-SECRET-KEY-1[0-9A-Z]{40,}"
    r"|eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{20,}|pat[A-Za-z0-9]{14}\.[0-9a-f]{64}|bk[a-z]{2}_[0-9a-f]{40}|lsv2_(?:pt|sk)_[0-9a-f]{32}_[0-9a-f]{10}"
    r"|pcsk_[A-Za-z0-9]{4,8}_[A-Za-z0-9]{40,}|aio_[A-Za-z0-9]{28}|nvapi-[\w-]{40,}|tvly-[\w-]{20,}|jina_[A-Za-z0-9]{40,}|e2b_[0-9a-f]{40}|fc-[0-9a-f]{32}"
    r"|[MNO][\w-]{23,27}\.[\w-]{6}\.[\w-]{27,}"
    r"|GOCSPX-[\w-]{20,}|[0-9a-f]{32}-us\d{1,2}|HRKU-[\w-]{30,}|sq0[a-z]{3}-[\w-]{22,}|PMAK-[0-9a-f]{24}-[0-9a-f]{34}|dckr_(?:pat|oat)_[\w-]{20,}"
    r"|oy2[a-z0-9]{43}|[0-2]/\d{15,}(?:/\d{10,})?:[0-9a-f]{32}|lin_(?:api|oauth)_[A-Za-z0-9]{30,}|ntn_[A-Za-z0-9]{40,}|secret_[A-Za-z0-9]{40,}|figd_[\w-]{30,}"
    r"|tskey-[a-z]+-[\w-]{15,}|pat-(?:na|eu)\d-[0-9a-f-]{30,}|key-[0-9a-f]{32}|SK[0-9a-f]{32}|dapi[0-9a-f]{32}(?:-\d)?|nfp_[A-Za-z0-9]{30,}"
    r"|xkeysib-[0-9a-f]{60,}-\w{16}|EAAA[\w-]{50,}|dp\.(?:pt|st|ct|sa|scim|audit)\.[\w.-]{30,}|ph[xs]_[A-Za-z0-9]{30,}|gsk_[A-Za-z0-9]{40,}|xai-[A-Za-z0-9]{60,}"
    r"|pplx-[A-Za-z0-9]{40,}|r8_[A-Za-z0-9]{30,}|AT[AC]TT3[\w=-]{50,}|ATBB[A-Za-z0-9]{24,}|CFPAT-[\w-]{40,}|LTAI[A-Za-z0-9]{12,}|gls?[ac]_[A-Za-z0-9_+/=]{30,}"
    r"|NRAK-[A-Z0-9]{27}|rzp_(?:live|test)_[A-Za-z0-9]{14,}|hv[sbr]\.[\w-]{20,}|rubygems_[a-f0-9]{48}|cio[A-Za-z0-9]{32}|sntry[su]_[\w=+/-]{40,}|rdme_[a-z0-9]{60,}"
    r"|amzn\.mws\.[0-9a-f-]{36}|EZ[AT]K[A-Za-z0-9]{50,}|ops_eyJ[\w+/=-]{50,}|A3-[A-Z0-9]{6}(?:-[A-Z0-9]{5,11}){4,5}|vc[pkiar]_[A-Za-z0-9]{20,}"
    r"|(?:bot)?\d{8,10}:AA[\w-]{32,33})(?![A-Za-z0-9])"
    r"|(?<=Private-Lines: )\d+\n(?:[A-Za-z0-9+/=]+(?:\n|\Z))+")


def _flags(text, pattern):
    def one(match):
        value = match["value"].strip("\"'")
        quoted = match["value"][0] in "\"'"
        if not quoted and (_FLAG_PLAIN.fullmatch(value) or name_kind(value) == "secret") or match[0].startswith("-p ") or _address_or_path(value):
            return match[0]
        return _group(match)
    return pattern.sub(one, text)


# vendor_AbC123...: a short lowercase prefix and a long mixed key is how new vendors write their keys.
_PREFIXED = re.compile(r"(?<![\w/.-])(?P<head>(?!sha\d|md5)[a-z][a-z0-9]{1,9}(?:[_-][a-z0-9]{1,6}){0,2}[_-])(?P<value>[A-Za-z0-9]{32,})(?![\w-])")


def _prefixed(match):
    v = match["value"]
    mixed = re.search(r"[a-z]", v) and re.search(r"[A-Z]", v) and re.search(r"\d", v) and entropy(v) >= 4
    return REMOVED if mixed else match[0]


def _inserted(text):
    """INSERT INTO users (email, password) VALUES (...): the value in the column's place."""
    if "values" not in text.lower():
        return text

    def one(match):
        columns = [c.strip().strip("\"'`[]") for c in match["columns"].split(",")]
        wanted = {i for i, c in enumerate(columns) if name_kind(c) == "secret"}
        if not wanted:
            return match[0]

        def row(found):
            cells = re.findall(r"[ \t\n]*(?:[NnEe]?'(?:[^']|'')*'|\"[^\"]*\"|[^,'\"()]*(?:\([^()]*\))?)[ \t\n]*", found[1])
            cells = [c for c in re.split(r",(?=(?:[^']*'[^']*')*[^']*$)", found[1])] if len(cells) < len(columns) else \
                re.split(r",(?=(?:[^']*'[^']*')*[^']*$)", found[1])
            return "(" + ",".join(re.sub(r"'.*'|\".*\"", "'" + REMOVED + "'", c, flags=re.S) if i in wanted else c
                                  for i, c in enumerate(cells)) + ")"
        return match["head"] + re.sub(r"\(((?:[^()']|'(?:[^']|'')*'|\([^()]*\))*)\)", row, match["rows"])
    return re.sub(r"(?i)(?P<head>\binsert[ ]+into[ ]+\S+[ ]*\((?P<columns>[^()]{1,2000})\)\s*values\s*)(?P<rows>\([^;]{1,20000})", one, text)


_ONCE = re.compile(r"(?i)\b(?:one[- ]time[ ](?:password|passcode|code|pin)|otp|(?:verification|security|login|2fa|mfa|authentication|sign-in|access)[ ]code)"
                   r"(?:[ ][a-z]+){0,4}?(?:[ ]is|:|[ ]=)[ ]*(?P<value>\d{3}[ -]?\d{3}|\d{4,8})\b")
_FOREIGN = re.compile(r"(?i)(?:mot de passe|senha|contraseña|contrasena|пароль|hasło|wachtwoord|kennwort|passwort|parola|şifre|lösenord|salasana|"
                      r"adgangskode|jelszó|heslo|パスワード|密码|密碼|口令|비밀번호|암호|पासवर्ड|كلمة المرور|סיסמה)"
                      r"(?:(?:[ ][^\s:：=]+){0,6}?[ ](?:est|es|ist|lautet|é|è|är|is)[ ]|[ ]*(?:[:：=]|は|是))[ ]*(?P<value>(?=[^\s]*[\d!@#$%^&*_]|[a-z]+[A-Z])[^\s]{5,})")


def _context(text, lower):
    for words, pattern, replace in _CONTEXT:
        if any(w in lower for w in words):
            text = _flags(text, pattern) if replace is None else pattern.sub(replace, text)
    return text


# ---- formats -----------------------------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _formats():
    rules = json.loads((Path(__file__).parent / "secret_rules.json").read_text())["rules"]
    by_word = {}
    for rule in rules:
        for word in rule["keywords"]:
            by_word.setdefault(word, []).append(rule)
    find = re.compile("|".join(re.escape(w) for w in sorted(by_word, key=len, reverse=True)))
    return by_word, find, {}


def _known_formats(text, lower):
    by_word, find, compiled = _formats()
    if not find.search(lower):
        return text
    done = set()
    for word, rules in by_word.items():
        if word not in lower:
            continue
        for rule in rules:
            if rule["id"] in done:
                continue
            done.add(rule["id"])
            pattern = compiled.get(rule["id"]) or compiled.setdefault(rule["id"], re.compile(rule["regex"]))

            def one(match, rule=rule):
                group = rule["group"] or next((i for i, g in enumerate(match.groups(), 1) if g), 0)
                value = match[group]
                if not value or REMOVED in value or rule["entropy"] and entropy(value) < rule["entropy"]:
                    return match[0]
                a, b = match.start(group) - match.start(), match.end(group) - match.start()
                return match[0][:a] + REMOVED + match[0][b:]
            text = pattern.sub(one, text)
    return text


def remove(text):
    """``text`` without its credentials."""
    if len(text) < 6:
        return text
    text = text.replace(MARKER, REMOVED)
    lower = text.lower()
    text = _OWN.sub(REMOVED, text)
    text = _PREFIXED.sub(_prefixed, text)
    text = _context(text, lower)
    if _ROOTS.search(lower):
        text = _inserted(_names(text))
        text = _layout(_spoken(text))
    if "phrase" in lower or "words" in lower or "mnemonic" in lower:
        text = _PHRASE.sub(_group, text)
    if "code" in lower or "otp" in lower or "one-time" in lower:
        text = _CODES.sub(lambda m: m["head"] + REMOVED + ("\n" if m["value"].endswith("\n") else ""), text)
        text = _ONCE.sub(_group, text)
    text = _FOREIGN.sub(_group, text)
    return _known_formats(text, lower).replace(REMOVED, MARKER)
