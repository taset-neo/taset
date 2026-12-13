"""Organization policy: what agents, automations and the network may do on this device.

An administrator places one JSON file in a machine-wide location (or points
``TASET_POLICY`` at it from device management). Every field may only narrow what
Taset already allows. A policy file that exists but cannot be read or validated
locks agent access, network delivery and automation down instead of being ignored.
"""

import hashlib
import json
import os
import re
import sys
from pathlib import Path

CLIENTS = ("claude", "codex", "gemini", "antigravity", "hermes", "copilot", "cursor", "goose", "opencode", "qwen",
           "kiro", "amp", "cline", "auggie", "mistral", "devin", "kilo", "droid", "custom")
REGISTER_CLIENTS = ("claude", "codex")  # agents whose CLI Taset can register the memory server with
RISKS = ("none", "read", "local_write", "external")  # increasing
CHANNELS = ("screen", "microphone", "system", "window", "note", "text", "pdf",
            "session", "media", "preference", "workmap", "trace")

DEFAULT = {
    "version": 1,
    "organization": "",
    "contact": "",
    "agents": {"clients": list(CLIENTS), "channels": None, "max_results": 10, "chat_tools": True, "chat_private": True},
    "recording": {"allowed": True, "apps_only": None, "excluded_apps": [], "excluded_sites": [],
                  "share_with_agents": True},
    "retention_days": None,
    "learning": True,
    "automation": {"max_risk": "external", "min_days": 3, "min_sources": 3},
    "network": {"webdav": True, "remote_server": True},
    "redact": [],
}

LOCKDOWN = {
    **DEFAULT,
    "agents": {"clients": [], "channels": [], "max_results": 1, "chat_tools": False, "chat_private": False},
    "recording": {"allowed": False, "apps_only": None, "excluded_apps": [], "excluded_sites": [],
                  "share_with_agents": False},
    "learning": False,
    "automation": {"max_risk": "none", "min_days": 3, "min_sources": 3},
    "network": {"webdav": False, "remote_server": False},
}


def managed_path():
    if os.environ.get("TASET_POLICY"):
        return Path(os.environ["TASET_POLICY"])
    if sys.platform == "darwin":
        return Path("/Library/Application Support/Taset Neo/policy.json")
    if os.name == "nt":
        return Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Taset Neo" / "policy.json"
    return Path("/etc/taset-neo/policy.json")


def _check(raw):
    if not isinstance(raw, dict):
        raise ValueError("policy must be a JSON object")
    unknown = set(raw) - set(DEFAULT)
    if unknown:
        raise ValueError("unknown policy fields: " + ", ".join(sorted(unknown)))
    if raw.get("version", 1) != 1:
        raise ValueError("unsupported policy version")
    policy = json.loads(json.dumps(DEFAULT))
    for key in ("organization", "contact"):
        if key in raw:
            if not isinstance(raw[key], str) or len(raw[key]) > 200:
                raise ValueError(f"{key} must be text up to 200 characters")
            policy[key] = raw[key]
    for section in ("agents", "automation", "network", "recording"):
        if section in raw:
            value = raw[section]
            if not isinstance(value, dict) or set(value) - set(DEFAULT[section]):
                raise ValueError(f"{section}: unknown or malformed fields")
            policy[section].update(value)
    agents = policy["agents"]
    if not isinstance(agents["clients"], list) or set(agents["clients"]) - set(CLIENTS):
        raise ValueError("agents.clients may list only: " + ", ".join(CLIENTS))
    if agents["channels"] is not None and (
        not isinstance(agents["channels"], list) or set(agents["channels"]) - set(CHANNELS)
    ):
        raise ValueError("agents.channels may list only: " + ", ".join(CHANNELS))
    if not isinstance(agents["max_results"], int) or not 1 <= agents["max_results"] <= 10:
        raise ValueError("agents.max_results must be 1–10")
    if not isinstance(agents["chat_tools"], bool):
        raise ValueError("agents.chat_tools must be true or false")
    if not isinstance(agents["chat_private"], bool):
        raise ValueError("agents.chat_private must be true or false")
    rec = policy["recording"]
    if not isinstance(rec["allowed"], bool):
        raise ValueError("recording.allowed must be true or false")
    if not isinstance(rec["share_with_agents"], bool):
        raise ValueError("recording.share_with_agents must be true or false")
    if rec["apps_only"] is not None and (not isinstance(rec["apps_only"], list) or not rec["apps_only"]
                                         or not all(isinstance(a, str) and a.strip() for a in rec["apps_only"])):
        raise ValueError("recording.apps_only must be null or a non-empty list of app identifiers")
    if rec["apps_only"] and len(rec["apps_only"]) > 20:
        raise ValueError("recording.apps_only may list at most 20 apps")
    for key in ("excluded_apps", "excluded_sites"):
        if not isinstance(rec[key], list) or len(rec[key]) > 500 or not all(isinstance(a, str) for a in rec[key]):
            raise ValueError(f"recording.{key} must be a list of up to 500 names")
    auto = policy["automation"]
    if auto["max_risk"] not in RISKS:
        raise ValueError("automation.max_risk must be one of: " + ", ".join(RISKS))
    for key in ("min_days", "min_sources"):
        if not isinstance(auto[key], int) or not 3 <= auto[key] <= 60:
            raise ValueError(f"automation.{key} must be 3–60 (it can only be raised)")
    for key, value in policy["network"].items():
        if not isinstance(value, bool):
            raise ValueError(f"network.{key} must be true or false")
    if "retention_days" in raw:
        days = raw["retention_days"]
        if days is not None and (not isinstance(days, int) or not 1 <= days <= 3650):
            raise ValueError("retention_days must be 1–3650 or null")
        policy["retention_days"] = days
    if "learning" in raw:
        if not isinstance(raw["learning"], bool):
            raise ValueError("learning must be true or false")
        policy["learning"] = raw["learning"]
    if "redact" in raw:
        rules = raw["redact"]
        if not isinstance(rules, list) or len(rules) > 50:
            raise ValueError("redact must be a list of up to 50 rules")
        for rule in rules:
            if not isinstance(rule, dict) or set(rule) - {"name", "pattern"} or not isinstance(rule.get("pattern"), str):
                raise ValueError("each redact rule needs a name and a pattern")
            if len(rule["pattern"]) > 300:
                raise ValueError("redact patterns are limited to 300 characters")
            try:
                re.compile(rule["pattern"])
            except re.error as error:
                raise ValueError(f"redact rule {rule.get('name', '?')!r} is not a valid pattern: {error}")
        policy["redact"] = rules
    return policy


_cache = {}


def current():
    """The effective policy with where it came from. Never raises."""
    path = managed_path()
    try:
        stat = path.stat()
    except FileNotFoundError:
        return {"policy": DEFAULT, "managed": False, "path": str(path), "digest": None, "error": None}
    except OSError as error:
        return {"policy": LOCKDOWN, "managed": True, "path": str(path), "digest": None,
                "error": f"policy could not be read: {error}"}
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key in _cache:
        return _cache[key]
    try:
        data = path.read_bytes()
        result = {"policy": _check(json.loads(data)), "managed": True, "path": str(path),
                  "digest": hashlib.sha256(data).hexdigest(), "error": None}
    except (OSError, ValueError) as error:
        result = {"policy": LOCKDOWN, "managed": True, "path": str(path), "digest": None,
                  "error": f"policy rejected, agent access locked: {error}"}
    _cache.clear()
    _cache[key] = result
    return result


def policy():
    return current()["policy"]


def _blocked(what):
    state = current()
    who = state["policy"]["organization"] or "your organization"
    reason = state["error"] or f"{what} is turned off by {who}'s policy"
    return ValueError(reason)


def require_client(client):
    if client not in policy()["agents"]["clients"]:
        raise _blocked(f"{client} access")


def require_agents():
    if not policy()["agents"]["clients"]:
        raise _blocked("agent access")


def recording_rules():
    return policy()["recording"]


def chat_tools_allowed():
    return policy()["agents"]["chat_tools"]


def chat_private_allowed():
    """Whether a chat started inside the app may read private sources when the person allows it."""
    return policy()["agents"]["chat_private"]


def require_network(kind):
    if not policy()["network"][kind]:
        raise _blocked({"webdav": "WebDAV delivery", "remote_server": "the hosted server"}[kind])


def agent_may_read(entry):
    allowed = policy()["agents"]["channels"]
    return allowed is None or (entry.get("channel") or entry.get("kind")) in allowed


def agent_limit(limit):
    return max(1, min(int(limit), policy()["agents"]["max_results"]))


def retention_cutoff(now):
    days = policy()["retention_days"]
    return None if days is None else now - days * 86400


def learning_allowed():
    return policy()["learning"]


def risk_allowed(risk):
    return RISKS.index(risk) <= RISKS.index(policy()["automation"]["max_risk"])


def redaction_patterns():
    """Compiled organization patterns, cached with the policy."""
    state = current()
    cached = state.get("_compiled")
    if cached is None:
        cached = [(r.get("name") or "custom", re.compile(r["pattern"])) for r in state["policy"]["redact"]]
        state["_compiled"] = cached
    return cached


def summary():
    state = current()
    p = state["policy"]
    return {
        "managed": state["managed"],
        "path": state["path"],
        "digest": state["digest"],
        "error": state["error"],
        "organization": p["organization"],
        "contact": p["contact"],
        "agents": p["agents"],
        "retention_days": p["retention_days"],
        "learning": p["learning"],
        "automation": p["automation"],
        "recording": p["recording"],
        "network": p["network"],
        "redaction_rules": [r.get("name") or "custom" for r in p["redact"]],
    }


def validate_file(path):
    """For administrators: check a policy before deploying it."""
    return _check(json.loads(Path(path).read_text()))
