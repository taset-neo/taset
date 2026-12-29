import time

from . import workflows


def extend(sub):
    sub.add_parser("doctor")
    sub.add_parser("keep", help="how long recordings and agent work are kept (notes and imports always stay)"
                   ).add_argument("days", choices=["status", "forever", "30", "90", "180", "365"])
    sub.add_parser("rescrub", help="remove passwords and keys from what was saved under older privacy rules")
    sub.add_parser("compact", help="shrink the workspace file: repeated text is indexed once, nothing is forgotten")
    sub.add_parser("protect-key").add_argument(
        "mode", choices=["file", "keychain", "dpapi"]
    )
    for op in ("backup", "restore"):
        cmd = sub.add_parser(op)
        cmd.add_argument("archive")
        cmd.add_argument(
            "--keys",
            required=True,
            help="separately protected live recovery key directory",
        )
    remote = sub.add_parser(
        "serve-mcp", help="serve one subject-bound workspace behind an HTTPS proxy"
    )
    for name in ["issuer", "resource", "subject", "public-key"]:
        remote.add_argument("--" + name, required=True)
    remote.add_argument(
        "--listen", choices=["127.0.0.1", "0.0.0.0"], default="127.0.0.1"
    )
    remote.add_argument("--port", type=int, default=8801)
    owner = sub.add_parser(
        "serve-review", help="serve the private owner UI behind a TLS identity proxy"
    )
    for name in ["issuer", "origin", "subject", "public-key"]:
        owner.add_argument("--" + name, required=True)
    owner.add_argument(
        "--listen", choices=["127.0.0.1", "0.0.0.0"], default="127.0.0.1"
    )
    owner.add_argument("--port", type=int, default=8802)
    pref = sub.add_parser(
        "preference", help="record an attributed preference for a workspace or task"
    )
    pref.add_argument("subject")
    pref.add_argument("value")
    scope = pref.add_mutually_exclusive_group(required=True)
    scope.add_argument("--task")
    scope.add_argument("--standing", action="store_true")
    pref.add_argument("--days", type=int)
    pref.add_argument("--share-with-agent", action="store_true")
    sub.add_parser("suggestions")
    sub.add_parser("runs")
    sub.add_parser("recover")
    sub.add_parser("review").add_argument("--port", type=int, default=0)
    sub.add_parser("learning").add_argument("value", choices=["on", "off", "forget"])
    sub.add_parser("imports").add_argument("value", choices=["on", "off", "status"])
    prev = sub.add_parser("preview")
    prev.add_argument("query")
    prev.add_argument("--destination", choices=["local", "webdav"], default="local")
    sub.add_parser("destination").add_argument(
        "url", help="HTTPS WebDAV collection or off"
    )
    sub.add_parser("cancel").add_argument("run")
    sub.add_parser("show").add_argument("run")
    sub.add_parser("dismiss").add_argument("family")
    edit = sub.add_parser("correct")
    edit.add_argument("citation")
    edit.add_argument("text")
    grant = sub.add_parser("grant")
    grant.add_argument("source")
    grant.add_argument("revision", type=int)
    grant.add_argument("audience", choices=["private", "agent"])


def dispatch(s, a):
    if a.cmd == "rescrub":
        return s.rescrub()
    if a.cmd == "compact":
        from . import folding, recorder

        # A Taset from before this format, still open, could not save once the format changes.
        if not folding.active(s.db) and recorder.running_elsewhere(s.directory):
            raise ValueError("Taset is recording in another window or in the app. Quit it, then run taset compact again")
        import sys
        from .retention import size

        if not folding.active(s.db) and size(s) > 50e6:
            print("Making memory smaller. About a minute and a half for each gigabyte; stopping it is safe and changes nothing.",
                  file=sys.stderr)
        return s.compact()
    if a.cmd == "keep":
        from . import retention

        if a.days == "status":
            return {"keep_days": retention.days(s), "past_kept_period": len(retention.expired(s)),
                    "bytes": retention.size(s)}
        retention.configure(s, 0 if a.days == "forever" else int(a.days))
        return retention.prune(s)
    if a.cmd == "protect-key":
        from .keys import protect

        return protect(s, a.mode)
    if a.cmd in ("backup", "restore", "doctor"):
        from . import recovery

        if a.cmd == "doctor":
            return recovery.doctor(s)
        return getattr(recovery, a.cmd)(s, a.archive, a.keys)
    if a.cmd == "serve-review":
        from .web import serve
        from .remote import WorkspaceVerifier
        from pathlib import Path
        from urllib.parse import urlsplit

        u = urlsplit(a.origin)
        if (
            u.scheme != "https"
            or not u.hostname
            or u.username
            or u.path
            or u.query
            or u.fragment
            or urlsplit(a.issuer).scheme != "https"
        ):
            raise ValueError(
                "an HTTPS issuer and public HTTPS origin without a path are required"
            )
        verifier = WorkspaceVerifier(
            a.issuer,
            a.origin,
            a.subject,
            Path(a.public_key).read_bytes(),
            "taset.owner",
        )
        return serve(
            s, a.port, public_origin=a.origin, verifier=verifier, listen=a.listen
        )
    if a.cmd == "serve-mcp":
        from .remote import serve

        return serve(s, a)
    if a.cmd == "preference":
        from .common import uid

        if a.days is not None and not 1 <= a.days <= 3650:
            raise ValueError("days must be 1–3650")
        item = {
            "claim": a.subject,
            "text": f"{a.subject}: {a.value}",
            "locator": "user statement",
            "task": a.task or "",
            "expires": time.time() + a.days * 86400 if a.days else None,
        }
        return s.ingest(a.subject, [item], uid(), a.share_with_agent, "preference")
    if a.cmd == "learning":
        with s.tx():
            s.setting_set("learning", "on" if a.value == "on" else "off")
            if a.value == "forget":
                s.db.execute("DELETE FROM lookup")
                s.db.execute("DELETE FROM session_pattern")
                s.db.execute("DELETE FROM muted")
                s.db.execute("DELETE FROM automation_feedback")
                s.db.execute("DELETE FROM settings WHERE name LIKE 'notice_%'")
        return {"learning": s.setting("learning")}
    if a.cmd == "imports":
        if a.value != "status":
            s.setting_set("capture", a.value)
        return {"capture": s.setting("capture", "on"), "mode": "selected imports only"}
    if a.cmd == "correct":
        sid, revision, _ = a.citation.split(".")
        return s.revise(sid, int(revision), ref=a.citation, text=a.text)
    if a.cmd == "grant":
        return s.revise(a.source, a.revision, agent=a.audience == "agent")
    if a.cmd == "destination":
        from .delivery import set_collection

        return set_collection(s, a.url)
    if a.cmd == "preview":
        return workflows.preview(
            s,
            a.query,
            destination=getattr(a, "destination", "local"),
            family=getattr(a, "family", None),
        )
    if a.cmd == "show":
        return workflows.inspect_run(s, a.run)
    if a.cmd == "runs":
        return workflows.runs(s)
    if a.cmd == "cancel":
        return workflows.cancel(s, a.run)
    if a.cmd == "recover":
        return workflows.recover(s)
    if a.cmd == "suggestions":
        return workflows.suggestions(s)
    if a.cmd == "dismiss":
        from .automations import note

        with s.tx():
            s.db.execute(
                "INSERT OR REPLACE INTO muted VALUES(?,?)",
                (a.family, time.time() + 30 * 86400),
            )
            note(s, a.family, "dismissed")
        return {"dismissed": a.family}
    if a.cmd == "review":
        from .web import serve

        return serve(s, a.port)
