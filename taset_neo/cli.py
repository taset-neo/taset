import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from . import agent_traces, commands, watch, meeting, traces, decisions, activity, signed_traces
from .inputs import read_input
from . import __version__
from .store import Store, uid


def parser():
    p = argparse.ArgumentParser(
        prog="taset", formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Taset Neo: a private memory of your workday, kept on this computer.\n\n"
                    "  taset           open Taset here: first-run questions, then record and ask\n"
                    "  taset record    record with no prompt (for a spare tab); Ctrl+C stops it\n"
                    "  taset reset     erase everything Taset remembers on this computer\n"
                    "  taset doctor    check that everything works")
    p.add_argument(
        "--home", default=os.environ.get("TASET_HOME", str(Path.home() / ".taset-neo"))
    )
    p.add_argument("--workspace", default="personal")
    p.add_argument("--version", action="version", version=f"taset {__version__}")
    sub = p.add_subparsers(dest="cmd", required=False)
    sub.add_parser("record", help="record continuously in this terminal until Ctrl+C")
    sub.add_parser("setup", help="ask the first-run questions again")
    rs = sub.add_parser("reset", help="erase everything Taset remembers (asks first)")
    rs.add_argument("--yes", action="store_true", help="erase without asking")
    imp = sub.add_parser("import")
    imp.add_argument("path")
    imp.add_argument(
        "--kind",
        choices=["auto", "text", "pdf", "session", "media", "workmap"],
        default="auto",
    )
    imp.add_argument("--share-with-agent", action="store_true")
    imp.add_argument("--reimport-deleted", action="store_true")
    note = sub.add_parser("note")
    note.add_argument("name")
    note.add_argument("text")
    note.add_argument("--share-with-agent", action="store_true")
    for name, arg in [
        ("context", "query"),
        ("evidence", "citation"),
        ("delete", "source"),
    ]:
        command = sub.add_parser(name)
        command.add_argument(arg)
        if name == "context":
            command.add_argument("--channel", help="screen, microphone, system, note, …")
            command.add_argument(
                "--since", help="inclusive source timestamp, ISO with timezone"
            )
            command.add_argument(
                "--until", help="exclusive source timestamp, ISO with timezone"
            )
        if name in ("context", "evidence"):
            command.add_argument("--task", default="")
    packet = sub.add_parser(
        "packet", help="retrieve one cited packet for alternative query phrasings"
    )
    packet.add_argument("queries", nargs="+")
    packet.add_argument("--task", default="")
    packet.add_argument("--since")
    packet.add_argument("--until")
    packet.add_argument("--limit", type=int, default=5)
    packet.add_argument("--channel")
    tl = sub.add_parser("timeline", help="list dated evidence for one local day, oldest first")
    tl.add_argument("day", nargs="?", default="today", help="YYYY-MM-DD, today or yesterday")
    tl.add_argument("--channel", action="append", help="repeat to include several channels")
    tl.add_argument("--days", action="store_true", help="list the days that have evidence")
    around = sub.add_parser("around", help="evidence recorded near one citation")
    around.add_argument("citation")
    around.add_argument("--seconds", type=int, default=90)
    hl = sub.add_parser("health", help="capture health and continuity of recorded sessions")
    hl.add_argument("day", nargs="?", help="limit to one local day: YYYY-MM-DD, today or yesterday")
    rc = sub.add_parser("recap", help="cited decisions, commitments and open questions for a day")
    rc.add_argument("day", nargs="?", default="today")
    rc.add_argument("--prepare", action="store_true", help="stage a follow-up draft for approval in Review")
    sub.add_parser("sources")
    sub.add_parser("mcp")
    br = sub.add_parser("brief", help="print cited context for an agent prompt or pipe")
    br.add_argument("queries", nargs="+", help="one or more phrasings of the question")
    br.add_argument("--limit", type=int, default=5)
    br.add_argument("--task", default="")
    br.add_argument("--json", action="store_true")
    br.add_argument("--owner", action="store_true",
                    help="include private sources (stays in your terminal; logged)")
    sg = sub.add_parser("signals", help="preview or save content-free usage signals to send the Taset team")
    sg.add_argument("--days", type=int, default=14)
    sg.add_argument("--export", metavar="FILE", help="write the file (needs --digest from the preview)")
    sg.add_argument("--digest", help="the digest printed by the preview you read")
    sm = sub.add_parser("simulate", help="write synthetic workdays into an empty workspace and score recommendations")
    sm.add_argument("persona", choices=["support", "finance", "engineer"])
    sm.add_argument("--days", type=int, default=10)
    sm.add_argument("--seed", type=int, default=7)
    ch = sub.add_parser("chat", help="ask any ACP agent (Claude Code, Codex, Gemini, Hermes) with memory attached")
    ch.add_argument("agent", nargs="?", help="claude, codex, gemini, hermes; omit to list agents")
    ch.add_argument("question", nargs="?")
    ch.add_argument("--cwd", help="folder the agent works in (default: an empty folder outside the workspace)")
    ch.add_argument("--allow-tools", action="store_true",
                    help="ask before each non-memory tool instead of declining it")
    ch.add_argument("--timeout", type=int, default=300)
    ag = sub.add_parser("agent", help="set up, test or demo Claude Code and Codex")
    agops = ag.add_subparsers(dest="operation", required=True)
    for op in ("setup", "test", "instructions"):
        cmd = agops.add_parser(op)
        cmd.add_argument("client", choices=["claude", "codex"])
        cmd.add_argument("--project", default=".", help="project folder the agent works in")
        if op == "setup":
            cmd.add_argument("--write-instructions", action="store_true",
                             help="also add a project skill (Claude) or AGENTS.md section (Codex)")
        if op == "instructions":
            cmd.add_argument("--write", action="store_true", help="write it; otherwise only preview")
        if op == "test":
            cmd.add_argument("--question", required=True)
            cmd.add_argument("--expect", help="text the answer must contain")
            cmd.add_argument("--timeout", type=int, default=240)
            cmd.add_argument("--model", help="model for this run only")
    dm = agops.add_parser("demo")
    dm.add_argument("client", choices=["claude", "codex"])
    dm.add_argument("--model", help="model for this run only")
    au = sub.add_parser("audit", help="what agents read, when, and what came back")
    au.add_argument("--days", type=int, default=7)
    au.add_argument("--client")
    au.add_argument("--verify", action="store_true", help="check the tamper-evident chain")
    au.add_argument("--export", metavar="FILE", help="write the full log as JSON lines")
    tr = sub.add_parser("trust", help="privacy and access report for owners and administrators")
    tr.add_argument("--markdown", action="store_true")
    tr.add_argument("--connections", action="store_true", help="also inspect agent connections")
    po = sub.add_parser("policy", help="show or check an organization policy")
    poops = po.add_subparsers(dest="operation", required=True)
    poops.add_parser("show")
    poops.add_parser("template")
    poops.add_parser("check").add_argument("file")
    sub.add_parser("retention").add_argument("operation", choices=["status", "apply"])
    au2 = sub.add_parser("automations", help="reviewed automation recommendations")
    auops = au2.add_subparsers(dest="operation")
    lst = auops.add_parser("list")
    lst.add_argument("--all", action="store_true", help="include withheld ones and why")
    prep = auops.add_parser("prepare", help="prepare a draft you approve in Review")
    prep.add_argument("family")
    prep.add_argument("--destination", choices=["local", "webdav"], default="local")
    auops.add_parser("dismiss").add_argument("family")
    client = sub.add_parser("connect", help="connect this workspace to an agent")
    client.add_argument("client", choices=["claude", "codex"])
    client.add_argument("--show", action="store_true", help="print the registration command")
    client.add_argument("--check", action="store_true",
                        help="inspect the CLI, registration and server without changing anything")
    sem = sub.add_parser(
        "semantic", help="build, query or remove a Mac-local English sentence index"
    )
    ops = sem.add_subparsers(dest="operation", required=True)
    ops.add_parser("build")
    ops.add_parser("forget")
    find = ops.add_parser("search")
    find.add_argument("query")
    find.add_argument("--task", default="")
    watch.register(sub)
    activity.register(sub)
    agent_traces.register(sub)
    signed_traces.register(sub)
    meeting.register(sub)
    traces.register(sub)
    decisions.register(sub)
    commands.extend(sub)
    return p


def local_day(value):
    """Resolve today/yesterday to a local calendar date; pass explicit dates through."""
    from datetime import date, timedelta

    offsets = {"today": 0, "yesterday": 1}
    if value in offsets:
        return (date.today() - timedelta(days=offsets[value])).isoformat()
    return value


def dispatch(s, a):
    if a.cmd == "activity":
        return activity.dispatch(s, a)
    if a.cmd == "agent-work":
        return agent_traces.dispatch(s, a)
    if a.cmd == "team-trace":
        return signed_traces.dispatch(s, a)
    if a.cmd == "meeting":
        return meeting.dispatch(s, a)
    if a.cmd == "decisions":
        return decisions.dispatch(s, a)
    if a.cmd == "trace":
        return traces.dispatch(s, a)
    if a.cmd == "semantic":
        from . import semantic

        if a.operation == "build":
            return semantic.build(s)
        if a.operation == "forget":
            return semantic.disable(s)
        return semantic.search(s, a.query, task=a.task)
    if a.cmd == "watch":
        return watch.dispatch(s, a)
    if a.cmd == "import":
        if s.setting("capture", "on") != "on":
            raise ValueError("imports paused")
        path, kind, spans = read_input(a.path, a.kind)
        return s.ingest(
            Path(path).name,
            spans,
            path,
            a.share_with_agent,
            kind,
            restore=a.reimport_deleted,
        )
    if a.cmd == "note":
        from .inputs import chunks

        return s.ingest(
            a.name, list(chunks(a.text, "note")), uid(), a.share_with_agent, "note"
        )
    if a.cmd == "context":
        return s.search(
            a.query, task=a.task, since=a.since, until=a.until, channel=a.channel
        )
    if a.cmd == "evidence":
        return s.evidence(a.citation, task=a.task)
    if a.cmd == "packet":
        from .retrieval import context_packet

        return context_packet(
            s, a.queries, a.limit, task=a.task, since=a.since, until=a.until, channel=a.channel
        )
    if a.cmd == "timeline":
        from . import timeline

        if a.days:
            return timeline.days(s)
        return timeline.day(s, local_day(a.day), channels=set(a.channel or []))
    if a.cmd == "around":
        from . import timeline

        return timeline.around(s, a.citation, a.seconds)
    if a.cmd == "health":
        from . import health, timeline

        if a.day:
            return health.captures(s, *timeline.day_bounds(local_day(a.day)))
        return health.captures(s)
    if a.cmd == "recap":
        from . import recap

        day = local_day(a.day)
        return recap.prepare(s, day) if a.prepare else recap.recap(s, day)
    if a.cmd == "sources":
        return s.sources()
    if a.cmd == "delete":
        return s.delete(a.source)
    if a.cmd == "mcp":
        from .agent import serve
        from .trust import apply_retention

        apply_retention(s)
        from . import retention
        retention.prune(s)
        from .acp import grant_valid
        return serve(s, private=grant_valid(s, os.environ.get("TASET_CHAT_GRANT", "")))
    if a.cmd == "signals":
        from . import signals

        if a.export:
            if not a.digest:
                raise ValueError("read the preview first, then pass its --digest")
            return signals.export(s, a.days, a.digest, a.export)
        return signals.preview(s, a.days)
    if a.cmd == "simulate":
        from . import simulate

        return {"simulated": simulate.run(s, a.persona, a.days, a.seed), "score": simulate.evaluate(s, a.persona)}
    if a.cmd == "brief":
        from .agentkit import brief

        return brief(s, a.queries, a.limit, owner=a.owner, fmt="json" if a.json else "md", task=a.task)
    if a.cmd == "agent":
        from . import agentkit

        home = str(Path(a.home).expanduser())
        if a.operation == "demo":
            return agentkit.demo(home, a.client, model=a.model)
        if a.operation == "setup":
            return agentkit.setup(a.client, home, a.workspace, a.project, a.write_instructions)
        if a.operation == "instructions":
            return agentkit.instructions(a.client, home, a.workspace, a.project, write=a.write)
        return agentkit.live_test(s, a.client, home, a.workspace, a.question, a.expect,
                                  project=a.project, timeout=a.timeout, model=a.model)
    if a.cmd == "audit":
        from . import audit
        import time as _time

        if a.verify:
            return audit.verify(s)
        if a.export:
            return audit.export(s, a.export)
        return audit.entries(s, since=_time.time() - a.days * 86400, client=a.client)
    if a.cmd == "trust":
        from . import trust

        data = trust.report(s, connections=a.connections)
        return trust.markdown(data) if a.markdown else data
    if a.cmd == "retention":
        from . import trust

        if a.operation == "apply":
            return trust.apply_retention(s)
        content = trust.report(s)["content"]
        return {"retention_days": trust.governance.policy()["retention_days"],
                "sources": content["sources"], "past_retention": content["past_retention"]}
    if a.cmd == "automations":
        from . import automations, workflows

        if a.operation == "prepare":
            return workflows.preview(s, "", destination=a.destination, family=a.family)
        if a.operation == "dismiss":
            a.cmd = "dismiss"
            return commands.dispatch(s, a)
        return automations.recommendations(s, include_withheld=getattr(a, "all", False))
    return commands.dispatch(s, a)


def chat(args):
    """Headless ACP run: progress on stderr, the answer on stdout."""
    from . import acp

    home = str(Path(args.home).expanduser())
    if not args.agent:
        _, avail = acp.catalog(home=home)
        found = [a for a in avail if a["found"]]
        for a in found or avail:
            state = "ready" if a["ready"] else "needs " + ", ".join(a["missing"])
            if a.get("connected"):
                state += ", connected"
            seen = (" (found: " + ", ".join(a["evidence"]) + ")") if a.get("evidence") else ""
            print(f"{a['id']:12} {a['name']:15} {state}{seen}")
        if found and len(found) < len(avail):
            print(f"{len(avail) - len(found)} more agents are supported but not on this Mac; "
                  "see Connections in the app.")
        return 0
    if not args.question:
        raise ValueError("give a question, for example: taset chat claude \"what did we decide about pricing?\"")

    def show(event):
        if event["kind"] == "tool" and event.get("title"):
            print(f"· {event['title']} {event.get('status', '')}".rstrip(), file=sys.stderr, flush=True)
        elif event["kind"] == "permission":
            print(f"· permission for {event['title']}: {event['choice']}", file=sys.stderr, flush=True)

    def ask(tool_call, options):
        if not sys.stdin.isatty():
            return None
        print(f"{tool_call.get('title', 'The agent')} wants to run.", file=sys.stderr)
        for i, option in enumerate(options, 1):
            print(f"  {i}. {option.get('name')}", file=sys.stderr)
        choice = input("Choose a number (Enter to cancel): ").strip()
        return options[int(choice) - 1]["optionId"] if choice.isdigit() and 0 < int(choice) <= len(options) else None

    entry = acp.entry_for(args.agent, home=home)
    cwd = args.cwd or acp.agent_folder(home, args.workspace)
    session = acp.Chat(entry, cwd, [acp.memory_server(home, args.workspace)], on_event=show, ask_permission=ask,
                       policy=acp.PermissionPolicy("ask" if args.allow_tools else "memory-only"))
    try:
        session.start(timeout=min(args.timeout, 180))
        attached = None
        try:
            from .store import Store
            with_store = Store(home, args.workspace)
            try:
                attached = acp.attach_context(with_store, args.question, entry["name"])
            finally:
                with_store.db.close()
        except Exception:
            attached = None
        if attached:
            print(f"· attached recent activity and {attached[1]} excerpts", file=sys.stderr, flush=True)
        session.prompt(args.question, args.timeout, context=attached[0] if attached else None)
    except acp.NeedsSignIn:
        login = entry.get("login")
        hint = f"Run `{' '.join(login)}` and try again." if login else "Sign in from the Chat page in the app."
        print(f"taset: {entry['name']} needs you to sign in. {hint}", file=sys.stderr)
        return 3
    except acp.AcpError as exc:
        print(f"taset: {exc}", file=sys.stderr)
        return 2
    finally:
        session.close()
    print(session.answer())
    return 0


def main():
    if sys.platform == "win32" and sys.argv[1:2] == ["_meeting-backend"]:
        from .windows_meeting import main as run_backend
        code = run_backend(sys.argv[2:])
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)  # stdin watcher can still be blocked at interpreter shutdown
    os.umask(0o077)
    args = parser().parse_args()
    try:
        if args.cmd in (None, "setup", "record", "reset"):
            from . import console

            if args.cmd == "record":
                return console.record(args.home, args.workspace)
            if args.cmd == "reset":
                return console.reset(args.home, yes=args.yes)
            if not (sys.stdin.isatty() and sys.stdout.isatty()):
                if args.cmd is None:
                    parser().print_help()
                    return 2
                raise ValueError("setup asks questions, so it needs a terminal you can type in")
            return console.run(args.home, args.workspace, again=args.cmd == "setup")
        if args.cmd == "connect" and args.check:
            from .connect import inspect

            print(json.dumps(inspect(args.client, args.home, args.workspace), indent=2))
            return 0
        if args.cmd == "policy":
            from . import governance

            if args.operation == "check":
                return print(json.dumps({"valid": True, "effective": governance.validate_file(args.file)}, indent=2)) or 0
            if args.operation == "template":
                return print(json.dumps(governance.DEFAULT, indent=2)) or 0
            return print(json.dumps(governance.summary(), indent=2)) or 0
        if args.cmd == "chat":
            return chat(args)
        if args.cmd == "connect":
            from .connect import register

            print(json.dumps(register(args.client, args.home, args.workspace, args.show), indent=2))
            return 0
        store = Store(args.home, args.workspace)
        try:
            result = dispatch(store, args)
            if isinstance(result, str):
                print(result)
            elif result is not None:
                encoding = (sys.stdout.encoding or '').lower().replace('-', '')
                print(json.dumps(result, ensure_ascii=encoding != 'utf8', indent=2))
        finally:
            store.db.close()
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"taset: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
