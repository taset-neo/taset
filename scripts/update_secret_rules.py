"""Turn a gitleaks.toml into taset_neo/secret_rules.json (known key formats, checked by taset_neo/credentials.py).

    python scripts/update_secret_rules.py gitleaks.toml LICENSE COMMIT

gitleaks is MIT licensed; its notice is kept in the output. Its patterns are written for Go's RE2, so inline
flags are scoped for Python, and the few rules that could be slow in Python or that credentials.py covers itself
are left out."""
import json
import re
import sys
import tomllib
from pathlib import Path

LEFT_OUT = {"generic-api-key", "curl-auth-header", "curl-auth-user", "kubernetes-secret-yaml", "private-key", "hashicorp-tf-password",
            "pkcs12-file"}


def scoped(pattern):
    """``a(?i)b`` applies to the rest of the enclosing group in RE2; Python needs ``a(?i:b)``."""
    pattern = pattern.replace(r"\z", r"\Z").replace("[[:alnum:]]", "[A-Za-z0-9]").replace("[:alnum:]", "A-Za-z0-9")
    while (at := pattern.find("(?i)", 1)) > 0:
        depth, i, in_class = 0, at + 4, False
        while i < len(pattern):
            c = pattern[i]
            if c == "\\":
                i += 2
                continue
            if in_class:
                in_class = c != "]"
            elif c == "[":
                in_class = True
            elif c == "(":
                depth += 1
            elif c == ")":
                if depth == 0:
                    break
                depth -= 1
            i += 1
        pattern = pattern[:at] + "(?i:" + pattern[at + 4:i] + ")" + pattern[i:]
    return pattern


def main(toml, licence, commit):
    rules = []
    for rule in tomllib.loads(Path(toml).read_text())["rules"]:
        if rule["id"] in LEFT_OUT or "regex" not in rule:
            continue
        # What stands before the vendor's name is never replaced; without it a search starts at the name, not at
        # each of the 50 characters before it.
        pattern = scoped(rule["regex"]).replace(r"[\w.-]{0,50}?", "")
        # On a screen a key is also followed by ) or < or a full stop.
        pattern = pattern.replace(r"""(?:[\x60'"\s;]|\\[nr]|$)""", r"(?![A-Za-z0-9_])")
        re.compile(pattern)
        rules.append({"id": rule["id"], "regex": pattern, "group": rule.get("secretGroup", 0),
                      "entropy": rule.get("entropy", 0), "keywords": [k.lower() for k in rule["keywords"]]})
    out = {"source": f"https://github.com/gitleaks/gitleaks config/gitleaks.toml at {commit}",
           "licence": Path(licence).read_text(), "rules": rules}
    target = Path(__file__).resolve().parents[1] / "taset_neo" / "secret_rules.json"
    target.write_text(json.dumps(out, indent=1) + "\n")
    print(len(rules), "rules ->", target)


if __name__ == "__main__":
    main(*sys.argv[1:])
