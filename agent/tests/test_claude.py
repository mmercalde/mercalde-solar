"""Claude as the model, and llama-server as the backup that only runs while
Claude is not answering."""

import json

import pytest
import requests

import llm

CFG = {"llm_url": "http://127.0.0.1:8080/v1/chat/completions",
       "llm_model": "gemma4", "claude": {"api_key": "k", "retry_seconds": 300}}
TOOLS = [{"type": "function", "function": {
    "name": "get_status", "description": "live status",
    "parameters": {"type": "object", "properties": {}}}}]


def response(status, body):
    r = requests.Response()
    r.status_code = status
    r._content = json.dumps(body).encode()
    return r


def claude_says(monkeypatch, body, status=200):
    sent = {}

    def post(url, json=None, headers=None, timeout=None):
        sent.update(url=url, json=json, headers=headers, timeout=timeout)
        return response(status, body)
    monkeypatch.setattr(llm.requests, "post", post)
    return sent


# --- the translation ----------------------------------------------------------

def test_the_request_is_in_anthropics_shape(monkeypatch):
    sent = claude_says(monkeypatch, {"content": [{"type": "text", "text": "ok"}]})
    llm.ClaudeLLM(CFG).chat([{"role": "system", "content": "SYS"},
                             {"role": "user", "content": "hi"}],
                            tools=TOOLS, temperature=0.2)
    p = sent["json"]
    assert sent["url"] == llm.CLAUDE_URL
    assert sent["headers"]["x-api-key"] == "k"
    assert sent["headers"]["anthropic-version"] == "2023-06-01"
    assert p["model"] == "claude-haiku-5-5"
    assert p["system"] == [{"type": "text", "text": "SYS",
                            "cache_control": {"type": "ephemeral"}}]
    assert p["messages"] == [{"role": "user",
                              "content": [{"type": "text", "text": "hi"}]}]
    assert p["tools"] == [{"name": "get_status", "description": "live status",
                           "input_schema": {"type": "object", "properties": {}}}]
    assert p["thinking"] == {"type": "disabled"}
    # This model refuses sampling parameters with a 400.
    assert "temperature" not in p


def test_a_tool_call_comes_back_in_the_shape_the_agent_reads(monkeypatch):
    claude_says(monkeypatch, {"stop_reason": "tool_use", "content": [
        {"type": "text", "text": "Looking."},
        {"type": "tool_use", "id": "toolu_1", "name": "get_history",
         "input": {"hours": 6}}]})
    msg = llm.ClaudeLLM(CFG).chat([{"role": "user", "content": "hi"}], tools=TOOLS)
    assert msg["content"] == "Looking."
    assert llm.LLM.tool_calls(msg) == [("toolu_1", "get_history", {"hours": 6})]


def test_a_round_of_tool_results_goes_back_as_one_user_turn(monkeypatch):
    sent = claude_says(monkeypatch, {"content": [{"type": "text", "text": "done"}]})
    blocks = [{"type": "tool_use", "id": "toolu_1", "name": "a", "input": {}},
              {"type": "tool_use", "id": "toolu_2", "name": "b", "input": {}}]
    llm.ClaudeLLM(CFG).chat([
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "", "_claude_content": blocks,
         "tool_calls": []},
        {"role": "tool", "tool_call_id": "toolu_1", "name": "a", "content": "A"},
        {"role": "tool", "tool_call_id": "toolu_2", "name": "b", "content": "B"},
        {"role": "user", "content": "Tool budget spent."}])
    turns = sent["json"]["messages"]
    assert [t["role"] for t in turns] == ["user", "assistant", "user"]
    assert turns[1]["content"] == blocks
    assert turns[2]["content"] == [
        {"type": "tool_result", "tool_use_id": "toolu_1", "content": "A"},
        {"type": "tool_result", "tool_use_id": "toolu_2", "content": "B"},
        {"type": "text", "text": "Tool budget spent."}]


def test_a_turn_the_local_model_started_can_be_finished_by_claude(monkeypatch):
    """llama-server's call ids can be empty or carry characters Anthropic
    refuses; the call and its result must still name each other."""
    sent = claude_says(monkeypatch, {"content": [{"type": "text", "text": "done"}]})
    llm.ClaudeLLM(CFG).chat([
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "call:1", "function": {"name": "a", "arguments": "{}"}},
            {"id": "", "function": {"name": "b", "arguments": '{"x": 1}'}}]},
        {"role": "tool", "tool_call_id": "call:1", "content": "A"},
        {"role": "tool", "tool_call_id": "", "content": "B"}])
    _, asst, results = sent["json"]["messages"]
    used = [b["id"] for b in asst["content"]]
    assert used == ["call_1", "call_2"]
    assert asst["content"][1]["input"] == {"x": 1}
    assert [b["tool_use_id"] for b in results["content"]] == used


def test_an_error_carries_claudes_own_reason(monkeypatch):
    claude_says(monkeypatch, {"type": "error", "error": {
        "type": "authentication_error", "message": "invalid x-api-key"}}, 401)
    with pytest.raises(llm.LLMError) as e:
        llm.ClaudeLLM(CFG).chat([{"role": "user", "content": "hi"}])
    assert str(e.value) == "Claude returned HTTP 401: invalid x-api-key"


def test_a_refusal_is_a_failure_not_an_empty_answer(monkeypatch):
    claude_says(monkeypatch, {"stop_reason": "refusal", "content": []})
    with pytest.raises(llm.LLMError):
        llm.ClaudeLLM(CFG).chat([{"role": "user", "content": "hi"}])


# --- the failover -------------------------------------------------------------

class Fake:
    def __init__(self, reply="ok"):
        self.reply, self.down, self.calls, self.seen = reply, False, 0, None

    def chat(self, messages, **kw):
        self.calls += 1
        self.seen = messages
        if self.down:
            raise llm.LLMError("no route")
        return {"role": "assistant", "content": self.reply}


class FakeBackup:
    manage = True

    def __init__(self):
        self.running, self.starts, self.stops = False, 0, 0

    def ready(self):
        return self.running

    def start(self):
        if not self.running:
            self.starts += 1
        self.running = True

    def stop(self):
        self.stops += 1
        self.running = False


@pytest.fixture
def rig():
    class Rig:
        now = 0.0
        said = []
    r = Rig()
    r.said = []
    r.claude, r.local, r.backup = Fake("claude"), Fake("local"), FakeBackup()
    r.llm = llm.FailoverLLM(CFG, primary=r.claude, local=r.local,
                            backup=r.backup, clock=lambda: r.now)
    # Synchronous, so the tests see what the threads would have done.
    r.llm._tell = lambda text: r.said.append(text)
    return r


def ask(r):
    out = r.llm.chat([{"role": "user", "content": "q"}])["content"]
    for t in list(llm.threading.enumerate()):
        if t.name == "llm-stop":
            t.join()
    return out


def test_claude_answers_and_the_backup_is_never_started(rig):
    assert ask(rig) == "claude"
    assert rig.backup.starts == 0 and rig.local.calls == 0 and rig.said == []


def test_a_backup_found_running_is_stopped_once_claude_answers(rig):
    rig.backup.running = True
    assert ask(rig) == "claude"
    assert rig.backup.stops == 1
    ask(rig)
    assert rig.backup.stops == 1


def test_claude_down_starts_the_backup_and_says_so_once(rig):
    rig.claude.down = True
    assert ask(rig) == "local"
    assert rig.backup.starts == 1
    assert len(rig.said) == 1 and "no route" in rig.said[0]
    rig.now = 100
    assert ask(rig) == "local"
    # Inside the retry window Claude is not tried again.
    assert rig.claude.calls == 1 and len(rig.said) == 1


def test_claude_back_stops_the_backup_and_says_so(rig):
    rig.claude.down = True
    ask(rig)
    rig.claude.down = False
    rig.now = 100
    assert ask(rig) == "local"          # still inside the retry window
    rig.now = 301
    assert ask(rig) == "claude"
    assert rig.backup.stops == 1 and not rig.backup.running
    assert len(rig.said) == 2 and "again" in rig.said[1]


def test_still_down_after_the_retry_window_stays_on_the_backup_quietly(rig):
    rig.claude.down = True
    ask(rig)
    rig.now = 301
    assert ask(rig) == "local"
    assert rig.claude.calls == 2 and len(rig.said) == 1
    assert rig.backup.starts == 1 and rig.backup.stops == 0


def test_the_local_model_never_sees_claudes_private_keys(rig):
    rig.claude.down = True
    rig.llm.chat([{"role": "assistant", "content": "", "_claude_content": [1],
                   "tool_calls": []}])
    assert rig.local.seen == [{"role": "assistant", "content": "",
                               "tool_calls": []}]


def test_both_down_is_the_same_error_the_agent_already_handles(rig):
    rig.claude.down = rig.local.down = True
    with pytest.raises(llm.LLMError):
        ask(rig)


# --- the unit -----------------------------------------------------------------

def backup(monkeypatch, tmp_path, health):
    monkeypatch.setattr(llm.Backup, "ready", lambda self: next(health))
    return llm.Backup(CFG, directory=str(tmp_path), sleep=lambda s: None)


def asked(tmp_path):
    f = tmp_path / "llama_backup.request"
    return f.read_text() if f.exists() else None


def test_start_asks_for_the_unit_and_waits_for_health(monkeypatch, tmp_path):
    b = backup(monkeypatch, tmp_path, iter([False, False, True]))
    b.start()
    assert asked(tmp_path) == "start\n"
    assert b.health == "http://127.0.0.1:8080/health"
    assert not (tmp_path / "llama_backup.request.tmp").exists()


def test_start_asks_nothing_of_a_server_already_answering(monkeypatch, tmp_path):
    backup(monkeypatch, tmp_path, iter([True])).start()
    assert asked(tmp_path) is None


def test_stop_asks_for_the_unit_to_stop(monkeypatch, tmp_path):
    backup(monkeypatch, tmp_path, iter([])).stop()
    assert asked(tmp_path) == "stop\n"


def test_a_unit_that_never_answers_says_so(monkeypatch, tmp_path):
    b = backup(monkeypatch, tmp_path, iter([False] * 100))
    with pytest.raises(llm.LLMError, match="not answering after 90 s"):
        b.start()


def test_a_request_that_cannot_be_written_says_so(monkeypatch, tmp_path):
    monkeypatch.setattr(llm.Backup, "ready", lambda self: False)
    b = llm.Backup(CFG, directory=str(tmp_path / "missing"), sleep=lambda s: None)
    with pytest.raises(llm.LLMError, match="could not ask"):
        b.start()


def test_unmanaged_means_the_unit_is_never_asked_for(monkeypatch, tmp_path):
    monkeypatch.setattr(llm.Backup, "ready", lambda self: False)
    b = llm.Backup(dict(CFG, llm_backup={"manage": False}),
                   directory=str(tmp_path), sleep=lambda s: None)
    with pytest.raises(llm.LLMError):
        b.start()
    b.stop()
    assert asked(tmp_path) is None


# --- which one the agent gets -------------------------------------------------

def test_no_key_means_the_local_model_alone_as_before():
    assert type(llm.build(dict(CFG, claude={"api_key": ""}))) is llm.LLM
    assert type(llm.build({k: v for k, v in CFG.items() if k != "claude"})) is llm.LLM
    assert type(llm.build(CFG)) is llm.FailoverLLM
