"""One report for an owner or administrator: where data lives, who can read it, what was read.

Every line is measured from this workspace and policy at the moment it is asked.
Nothing here is a promise that is not checked by the code paths it describes.
"""

import time
from collections import Counter
from datetime import datetime

from . import audit, governance


def report(store, connections=False):
    from .recovery import doctor

    rules = governance.summary()
    sources = store.sources()
    shared_kinds = Counter()
    for row in store.db.execute("SELECT id,metadata FROM source WHERE agent=1"):
        shared_kinds[store.open(row["id"], row["metadata"])["kind"]] += 1
    cutoff = governance.retention_cutoff(time.time())
    expired = 0
    if cutoff is not None:
        expired = store.db.execute("SELECT count(*) FROM source WHERE changed < ?", (cutoff,)).fetchone()[0]
    health = doctor(store)
    result = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "workspace": store.directory.name,
        "storage": {
            "directory": str(store.directory.resolve()),
            "location": "This device only",
            "encryption": "AES-256-GCM per excerpt and per source name; search terms are keyed hashes",
            "key_storage": store.key_storage,
            "integrity": health["integrity"],
            "exports_directory": str((store.directory / "exports").resolve()),
        },
        "content": {
            "sources": len(sources),
            "shared_with_agents": sum(1 for s in sources if s["agent"]),
            "shared_by_kind": dict(shared_kinds),
            "private": sum(1 for s in sources if not s["agent"]),
            "past_retention": expired,
        },
        "agents": {
            "allowed_clients": rules["agents"]["clients"],
            "channels": rules["agents"]["channels"] or "all shared",
            "max_results_per_request": rules["agents"]["max_results"],
            "access": "only sources the owner shared, through the local memory server; every read is logged",
            "activity_7_days": audit.stats(store, 7),
            "audit_chain": audit.verify(store),
        },
        "network": {
            "taset_model_calls": "none: Taset runs no hosted model; connected agents use their own sign-in",
            "webdav_destination": "configured" if store.setting("dav") else "not configured",
            "webdav_allowed": rules["network"]["webdav"],
            "hosted_server_allowed": rules["network"]["remote_server"],
            "telemetry": "none",
        },
        "learning": {"state": store.setting("learning", "off"), "allowed": rules["learning"]},
        "automation": {
            "highest_allowed_risk": rules["automation"]["max_risk"],
            "evidence_required": f"{rules['automation']['min_days']} days and {rules['automation']['min_sources']} sources",
            "execution": "Never automatic: each run is a preview the owner approves by its exact digest",
        },
        "retention_days": rules["retention_days"],
        "policy": {k: rules[k] for k in ("managed", "path", "digest", "error", "organization", "contact",
                                         "redaction_rules")},
        "limits": [
            "A program running as the same computer account (including an agent with shell access) "
            "can run the taset command as the owner. The agent boundary is the memory server; use "
            "agent sandboxing or a separate account where that matters.",
            "Built-in redaction recognizes common credential formats and the organization's patterns; "
            "it cannot recognize every kind of sensitive text.",
        ],
    }
    if connections:
        from .connect import inspect

        home = store.directory.parent
        result["connections"] = {
            client: {k: v for k, v in inspect(client, home, store.directory.name, store=store).items()
                     if k in ("cli", "registration", "server", "next_step")}
            for client in governance.REGISTER_CLIENTS
        }
    return result


KEY_PLACES = {"owner-file": "a private file in the workspace folder", "keychain": "the macOS Keychain",
              "dpapi": "Windows DPAPI for this account"}


def plural(n, one, many=None):
    return f"{n} {one if n == 1 else (many or one + 's')}"


def markdown(data):
    lines = [f"# Taset Neo privacy and access report: {data['workspace']}",
             "", f"Generated {data['generated_at']}.", ""]
    p = data["policy"]
    if p["error"]:
        lines += [f"**Policy problem:** {p['error']}", ""]
    if p["managed"]:
        who = p["organization"] or "Organization"
        lines += [f"Managed by {who} policy at `{p['path']}` (sha256 `{(p['digest'] or '')[:12]}`)."
                  + (f" Contact: {p['contact']}." if p["contact"] else ""), ""]
    else:
        lines += ["No organization policy is installed; owner settings apply.", ""]
    s, c, a, n = data["storage"], data["content"], data["agents"], data["network"]
    lines += [
        "## Where data is stored",
        f"- {s['location']}: `{s['directory']}`",
        f"- {s['encryption']}. Key kept in {KEY_PLACES.get(s['key_storage'], s['key_storage'])}. "
        f"Integrity check: {s['integrity']}.",
        "",
        "## What agents can read",
        f"- {c['shared_with_agents']} of {plural(c['sources'], 'source')} shared with agents; {c['private']} private.",
        f"- Allowed agents: {', '.join(a['allowed_clients']) or 'none'}. Channels: "
        f"{a['channels'] if isinstance(a['channels'], str) else ', '.join(a['channels']) or 'none'}. "
        f"At most {a['max_results_per_request']} excerpts per request.",
        f"- Last 7 days: {plural(a['activity_7_days']['requests'], 'agent request')} returned "
        f"{plural(a['activity_7_days']['citations_returned'], 'citation')}"
        + (" (" + ", ".join(f"{k}: {v}" for k, v in a["activity_7_days"]["by_client"].items()) + ")"
           if a["activity_7_days"]["by_client"] else "") + ".",
        f"- Audit log: {plural(a['audit_chain']['entries'], 'entry', 'entries')}, chain "
        + ("verified." if a["audit_chain"]["ok"] else "**broken: " + a["audit_chain"]["problem"] + "**"),
        "",
        "## Network",
        f"- {n['taset_model_calls']}. Telemetry: {n['telemetry']}.",
        f"- WebDAV delivery: {n['webdav_destination']}, {'allowed' if n['webdav_allowed'] else 'blocked by policy'}. "
        f"Hosted server: {'allowed' if n['hosted_server_allowed'] else 'blocked by policy'}.",
        "",
        "## Learning and automation",
        f"- Learning is {data['learning']['state']}" + ("" if data["learning"]["allowed"] else " (disabled by policy)") + ".",
        f"- Highest allowed automation risk: {data['automation']['highest_allowed_risk']}. "
        f"Recommendations need {data['automation']['evidence_required']}. {data['automation']['execution']}.",
        "- Retention: " + (f"{data['retention_days']} days; {c['past_retention']} sources are past it and hidden."
                            if data["retention_days"] else "kept until the owner deletes them."),
        "",
    ]
    if data.get("connections"):
        lines.append("## Agent connections")
        for client, info in data["connections"].items():
            lines.append(f"- {client}: {info['registration']['state']}. {info['next_step']}")
        lines.append("")
    lines += ["## Known limits"] + [f"- {item}" for item in data["limits"]]
    return "\n".join(lines) + "\n"


def apply_retention(store):
    """Delete sources older than the policy's retention period. Returns what was removed."""
    cutoff = governance.retention_cutoff(time.time())
    if cutoff is None:
        return {"retention_days": None, "deleted": []}
    old = [r[0] for r in store.db.execute("SELECT id FROM source WHERE changed < ?", (cutoff,))]
    for sid in old:
        store.delete(sid)
    return {"retention_days": governance.policy()["retention_days"], "deleted": old}
