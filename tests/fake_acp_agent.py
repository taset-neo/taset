"""A tiny ACP agent for tests. Behaviour is chosen by the FAKE_ACP environment variable.

ok        initialize, session/new, then for each prompt: a thought, a tool call that asks
          permission (titled after the memory tool), a plan and a cited answer.
auth      session/new fails with auth_required until authenticate succeeds.
shell     the tool call is a shell command, so permission goes to the person.
crash     exit during initialize.
"""

import json
import os
import sys

MODE = os.environ.get("FAKE_ACP", "ok")
authed = MODE != "auth"
REF = os.environ.get("FAKE_REF", "0" * 32 + ".1.1")
pending = {}
next_id = 1000


def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def update(session, body):
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session, "update": body}})


def ask(method, params):
    global next_id
    next_id += 1
    send({"jsonrpc": "2.0", "id": next_id, "method": method, "params": params})
    while True:
        message = json.loads(sys.stdin.readline())
        if message.get("id") == next_id and "method" not in message:
            return message


for line in sys.stdin:
    msg = json.loads(line)
    method, ident, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method == "initialize":
        if MODE == "crash":
            sys.stderr.write("adapter exploded\n")
            sys.exit(3)
        send({"jsonrpc": "2.0", "id": ident, "result": {
            "protocolVersion": 1, "agentInfo": {"name": "fake", "version": "1"},
            "agentCapabilities": {"mcpCapabilities": {"stdio": True}},
            "authMethods": [{"id": "login", "name": "Log in"}]}})
    elif method == "authenticate":
        authed = True
        send({"jsonrpc": "2.0", "id": ident, "result": {}})
    elif method == "session/new":
        if not authed:
            send({"jsonrpc": "2.0", "id": ident, "error": {"code": -32000, "message": "Authentication required"}})
            continue
        servers = params.get("mcpServers", [])
        send({"jsonrpc": "2.0", "id": ident, "result": {
            "sessionId": "s1", "modes": {"currentModeId": "default",
                                         "availableModes": [{"id": "default", "name": "Default"}]},
            "_meta": {"servers": servers}}})
        sys.stderr.write("servers " + json.dumps([s["name"] for s in servers]) + "\n")
    elif method == "session/prompt":
        text = params["prompt"][0]["text"]
        update("s1", {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "thinking"}})
        title = "rm -rf build" if MODE == "shell" else "mcp__taset__context_packet"
        update("s1", {"sessionUpdate": "tool_call", "toolCallId": "t1", "title": title,
                      "kind": "execute" if MODE == "shell" else "fetch", "status": "pending"})
        reply = ask("session/request_permission", {
            "sessionId": "s1", "toolCall": {"toolCallId": "t1", "title": title},
            "options": [{"optionId": "yes", "name": "Allow", "kind": "allow_once"},
                        {"optionId": "no", "name": "Reject", "kind": "reject_once"}]})
        outcome = reply["result"]["outcome"]
        allowed = outcome.get("outcome") == "selected" and outcome.get("optionId") == "yes"
        update("s1", {"sessionUpdate": "tool_call_update", "toolCallId": "t1",
                      "status": "completed" if allowed else "failed",
                      "content": [{"type": "content", "content": {"type": "text", "text": "Atlas excerpt"}}]})
        update("s1", {"sessionUpdate": "plan", "entries": [{"content": "Search memory", "status": "completed"}]})
        first = "Taset Neo" in text
        answer = f"March 12 [{REF}]" if allowed else "I was not allowed."
        update("s1", {"sessionUpdate": "agent_message_chunk",
                      "content": {"type": "text", "text": ("guided " if first else "") + answer}})
        send({"jsonrpc": "2.0", "id": ident, "result": {"stopReason": "end_turn"}})
    elif method == "session/cancel":
        pass
    elif ident is not None:
        send({"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "nope"}})
