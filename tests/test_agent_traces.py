import json
import os
import time
from datetime import datetime, timezone

import pytest

from taset_neo import agent_traces as t
from taset_neo import brief_context, timeline
from taset_neo.store import Store

NOW = time.time()


def stamp(minutes_ago):
    return datetime.fromtimestamp(NOW - minutes_ago * 60, timezone.utc).isoformat().replace("+00:00", "Z")


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return path


def claude_session(home, sid="s1", cwd="/work/billing", minutes=30):
    base = {"sessionId": sid, "cwd": cwd, "gitBranch": "main"}
    return write(home / ".claude/projects/-work-billing" / f"{sid}.jsonl", [
        {"type": "ai-title", "aiTitle": "Fix export timeout", "sessionId": sid},
        {**base, "type": "user", "timestamp": stamp(minutes),
         "message": {"role": "user", "content": "Fix the CSV export timeout for Globex. api_key=sk-proj-abcdefghijklmnopqrstuvwxyz123"}},
        {**base, "type": "user", "timestamp": stamp(minutes), "message": {"role": "user", "content": "<system-reminder>ignore</system-reminder>"}},
        {**base, "type": "assistant", "timestamp": stamp(minutes - 1), "message": {"role": "assistant", "content": [
            {"type": "text", "text": "Looking at the exporter first."},
            {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/work/billing/export.py"}},
            {"type": "tool_use", "id": "t2", "name": "Edit", "input": {"file_path": "/work/billing/export.py"}},
            {"type": "tool_use", "id": "t3", "name": "Bash", "input": {"command": "pytest -q tests/test_export.py"}},
            {"type": "tool_use", "id": "t4", "name": "mcp__taset__context_search", "input": {"query": "x"}}]}},
        {**base, "type": "user", "timestamp": stamp(minutes - 2), "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "def export(): ..."},
            {"type": "tool_result", "tool_use_id": "t2", "content": "ok"},
            {"type": "tool_result", "tool_use_id": "t3", "content": "1 failed: ERR_EXPORT_TIMEOUT", "is_error": True}]}},
        {**base, "type": "assistant", "timestamp": stamp(minutes - 3), "message": {"role": "assistant", "content": [
            {"type": "text", "text": "Batched rows in 500s; the export test still fails on the timeout."}]}},
        # totalDuration is wall-clock since the process started (here a session left open for two days).
        {"type": "cost-state", "totalCostUSD": 0.42, "totalDuration": 172_800_000, "totalAPIDuration": 120000,
         "totalToolDuration": 60000, "sessionId": sid},
    ])


def codex_session(home, minutes=20):
    return write(home / ".codex/sessions/2026/11/28/rollout-x-c1.jsonl", [
        {"type": "session_meta", "timestamp": stamp(minutes), "payload": {"id": "c1", "cwd": "/work/site"}},
        {"type": "response_item", "timestamp": stamp(minutes), "payload": {
            "type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>x"}]}},
        {"type": "response_item", "timestamp": stamp(minutes), "payload": {
            "type": "message", "role": "user", "content": [{"type": "input_text", "text": "Update the pricing page copy"}]}},
        {"type": "response_item", "timestamp": stamp(minutes - 1), "payload": {
            "type": "custom_tool_call", "name": "exec", "call_id": "a",
            "input": 'text(await tools.exec_command({workdir:"/work/site",cmd:`npm run build\\nnpm test`}))'}},
        {"type": "response_item", "timestamp": stamp(minutes - 1), "payload": {
            "type": "custom_tool_call", "name": "exec", "call_id": "b",
            "input": "text(await tools.write_stdin({session_id:1,chars:\"\"}))"}},
        {"type": "response_item", "timestamp": stamp(minutes - 1), "payload": {
            "type": "custom_tool_call_output", "call_id": "a", "output": [{"type": "input_text", "text": "build ok"}]}},
        {"type": "response_item", "timestamp": stamp(minutes - 2), "payload": {
            "type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Copy updated and built."}]}},
        {"type": "event_msg", "timestamp": stamp(minutes - 2), "payload": {"type": "task_complete", "duration_ms": 90000}},
    ])


@pytest.fixture
def home(tmp_path):
    return tmp_path / "home"


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "taset"), "w")
    yield s
    s.db.close()


def test_claude_session_keeps_requests_actions_and_final_answer(home):
    meta, steps = t.read("claude", claude_session(home))
    texts = [s["text"] for s in steps]
    assert meta["title"] == "Fix export timeout" and meta["project"] == "/work/billing" and meta["cost"] == 0.42
    assert texts[0].startswith("Fix the CSV export timeout")
    assert not any("system-reminder" in x for x in texts)  # injected text is not your request
    assert "Looking at the exporter first." not in texts  # in-between remark dropped
    assert texts[-1].startswith("Batched rows")  # the final answer stays
    assert "edited /work/billing/export.py" in texts and not any(x.startswith("read ") for x in texts)
    bash = next(s for s in steps if s["text"].startswith("ran: pytest"))
    assert bash["ok"] is False and "ERR_EXPORT_TIMEOUT" in bash["outcome"]
    assert not any("context_search" in x for x in texts)  # Taset's own reads are not remembered


def test_codex_session_reads_commands_inside_code_mode_and_skips_polling(home):
    meta, steps = t.read("codex", codex_session(home))
    texts = [s["text"] for s in steps]
    assert meta["project"] == "/work/site" and meta["seconds"] == 90
    assert texts[0] == "Update the pricing page copy"
    assert "ran: npm run build; npm test" in texts
    assert not any("write_stdin" in x for x in texts)
    assert texts[-1] == "Copy updated and built."


def test_a_resumed_session_reports_only_its_own_cost_and_time(home):
    path = claude_session(home, sid="s2")
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    copied = {"type": "cost-state", "totalCostUSD": 10.0, "totalAPIDuration": 600000, "sessionId": "s1"}
    rows[-1] = {**rows[-1], "totalCostUSD": 10.42, "totalAPIDuration": 720000}  # 10 min and $10 came before
    write(path, [copied, *rows])
    meta, _ = t.read("claude", path)
    assert meta["cost"] == 0.42 and meta["seconds"] == 180


def test_chats_under_a_custom_taset_home_are_skipped_too(home, tmp_path):
    custom = tmp_path / "elsewhere"
    path = claude_session(home, cwd=str(custom / "agent-sessions/personal"))
    assert t.read("claude", path)[1] and t.read("claude", path, custom)[1] == []


def test_a_new_reader_reads_sessions_already_in_memory_again(store, home, monkeypatch):
    claude_session(home)
    t.configure(store, "claude", True)
    assert t.sync(store, home=home, force=True)["read"] == 1
    assert t.sync(store, home=home, force=True)["read"] == 0
    monkeypatch.setattr(t, "READER", t.READER + 1)
    assert t.sync(store, home=home, force=True)["read"] == 1


def test_codex_chat_started_inside_taset_is_not_read_back(home):
    """An in-app chat may have read private memory; its Codex log must not come back as shared agent work."""
    path = codex_session(home)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    rows[0]["payload"]["cwd"] = str(home / ".taset-neo/agent-sessions/personal")
    write(path, rows)
    meta, steps = t.read("codex", path)
    assert steps == []


def test_a_windows_chat_folder_is_recognised_too():
    assert t._inside_taset(r"C:\Users\ana\.taset-neo\agent-sessions\personal")
    assert not t._inside_taset(r"C:\Users\ana\work\taset-neo")


def test_digest_says_where_what_and_how_it_went(home):
    meta, steps = t.read("claude", claude_session(home))
    text = t.digest(meta, steps)
    assert "Claude Code session in billing on branch main: Fix export timeout." in text
    assert "ran 1 command" in text and "changed export.py" in text and "1 step failed" in text
    assert "Cost $0.42." in text
    assert meta["seconds"] == 180 and "Working time about 3 min." in text  # not the two days it sat open


def test_nothing_is_read_until_an_agent_is_turned_on(store, home):
    claude_session(home)
    assert t.sync(store, home=home) == {"read": 0, "unchanged": 0, "skipped": 0, "failed": 0}
    assert t.status(store)["sessions"] == 0


def test_sync_reads_once_removes_credentials_and_stays_private(store, home):
    claude_session(home)
    codex_session(home)
    t.configure(store, "claude", True)
    t.configure(store, "codex", True)
    assert t.sync(store, home=home, force=True)["read"] == 2
    assert t.sync(store, home=home)["unchanged"] == 2
    found = store.search("CSV export timeout Globex", learn=False)["items"]
    assert found and "sk-proj-" not in json.dumps(found) and "[credential removed]" in found[0]["text"]
    assert store.search("CSV export timeout Globex", agent=True, learn=False)["items"] == []  # private by default
    with pytest.raises(ValueError):
        t.share(store, True, consent="yes")
    t.share(store, True, consent=t.SHARE_TEXT)
    assert t.sync(store, home=home, force=True)["read"] == 2  # read again for the new audience
    assert store.search("CSV export timeout Globex", agent=True, learn=False)["items"]


def test_changed_session_is_read_again(store, home):
    path = claude_session(home)
    t.configure(store, "claude", True)
    t.sync(store, home=home, force=True)
    with path.open("a") as f:
        f.write(json.dumps({"type": "user", "sessionId": "s1", "cwd": "/work/billing", "timestamp": stamp(1),
                            "message": {"role": "user", "content": "Also add a retry"}}) + "\n")
    os.utime(path, (NOW - 3600, NOW - 3600))  # settled
    assert t.sync(store, home=home, now=NOW)["read"] == 1
    assert store.search("Also add a retry", learn=False)["items"]


def test_tasets_own_chats_are_not_read(store, home):
    write(home / ".claude/projects/-Users-me--taset-neo-agent-sessions-personal/x.jsonl", [
        {"type": "user", "sessionId": "x", "cwd": "/Users/me/.taset-neo/agent-sessions/personal",
         "timestamp": stamp(5), "message": {"role": "user", "content": "recap my day"}}])
    t.configure(store, "claude", True)
    assert t.sync(store, home=home, force=True)["read"] == 0


def test_day_and_summary_show_one_row_per_session(store, home):
    claude_session(home)
    t.configure(store, "claude", True)
    t.sync(store, home=home, force=True)
    day = datetime.fromtimestamp(NOW - 30 * 60).astimezone().date().isoformat()
    rows = [e for e in timeline.day(store, day)["events"] if e["channel"] == "agent"]
    assert len(rows) == 1 and rows[0]["steps"] >= 5 and "Fix export timeout" in rows[0]["excerpt"]
    data = brief_context.summary(store, NOW - 3600, NOW, agent=False)
    assert len(data["agent_work"]) == 1 and data["agent_work"][0]["agent"] == "Claude Code"
    assert not [o for o in data["other"] if o["channel"] == "Agent work"]
    assert "Claude Code:" in brief_context.render(data)


def test_long_sessions_list_every_changed_file():
    steps = [{"role": "tool", "text": f"edited /w/f{i}.py", "at": None} for i in range(12)]
    meta = {"agent": "Claude Code", "session": "s", "project": "/w", "branch": None, "title": None,
            "cost": None, "seconds": None}
    out = t.spans(meta, steps)
    assert "and 4 more" in out[0]["text"]
    assert out[1]["role"] == "files" and "/w/f11.py" in out[1]["text"] and "All 12 files" in out[1]["text"]
