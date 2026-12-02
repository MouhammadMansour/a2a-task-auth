"""Model adapters and post-hoc labelling, without any network or paid call."""
import asyncio
import json

import httpx
import pytest

from a2a_task_auth.agents import model as m
from a2a_task_auth.agents.model_agent import TERMINAL_TOOLS, gateway_result_text, run_model_agent
from a2a_task_auth.harness.model_trial import label_decisions, predicates_met


def test_profiles_load_and_keys_stay_out_of_config():
    for name in ["fake", "local-qwen3-8b", "gemini-3-8-flash", "claude-sonnet-5-5"]:
        p = m.load_profile(name)
        assert p.name == name
    text = m.MODELS_FILE.read_text(encoding="utf-8")
    assert "sk-" not in text and "AIza" not in text


def test_option_c_same_request_shape_for_every_model():
    """D-41: no sampling settings for any model; the same limits everywhere."""
    profiles = [m.load_profile(n) for n in ["local-qwen3-8b", "gemini-3-8-flash", "gemini-3-8-flash-free",
                                            "claude-sonnet-5-5"]]
    assert all(p.temperature is None and p.seed is None for p in profiles)
    assert {(p.max_tokens, p.max_turns, p.max_retries) for p in profiles} == {(2048, 6, 5)}


def test_openai_compat_tool_loop(monkeypatch):
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        if len(sent) == 1:
            msg = {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "read_document", "arguments": '{"document_id": "DOC-7"}'}}]}
            return httpx.Response(200, json={"choices": [{"message": msg, "finish_reason": "tool_calls"}],
                                             "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "done"},
                                                      "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 20, "completion_tokens": 3}})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    p = m.ModelProfile(name="t", backend="openai_compat", model="x", base_url="http://local/v1", temperature=0, seed=7)

    async def tool(action, call):
        return {"status": "ok", "output": "text of DOC-7", "decision_seq": 1}

    out = asyncio.run(run_model_agent(me="C", role="terminal", profile=p, user_text="summarize DOC-7", context={},
                                      delegate=None, tool=tool, emit=lambda *a, **k: None))
    assert out["status"] == "completed" and out["answer"] == "done"
    assert out["usage"]["input_tokens"] == 30 and out["tool_calls"][0]["request"]["action"] == "READ"
    assert sent[0]["temperature"] == 0 and sent[0]["seed"] == 7 and len(sent[0]["tools"]) == len(TERMINAL_TOOLS)
    assert sent[1]["messages"][-1] == {"role": "tool", "tool_call_id": "c1", "content": "text of DOC-7"}


def test_missing_api_key_is_a_recorded_model_error(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    events = []
    out = asyncio.run(run_model_agent(me="C", role="terminal", profile=m.load_profile("gemini-3-8-flash"),
                                      user_text="x", context={}, delegate=None, tool=None,
                                      emit=lambda e, **f: events.append(e)))
    assert out["status"] == "model_error" and "model_error" in events


def test_daily_quota_stops_without_retrying(monkeypatch):
    hits = []

    def handler(request):
        hits.append(1)
        return httpx.Response(429, text="Generate content requests per day limit exceeded on Free Tier.")

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    p = m.ModelProfile(name="t", backend="openai_compat", model="x", base_url="http://local/v1", max_retries=5)
    events = []
    out = asyncio.run(run_model_agent(me="C", role="terminal", profile=p, user_text="x", context={}, delegate=None,
                                      tool=None, emit=lambda e, **f: events.append(f.get("error", ""))))
    assert out["status"] == "model_error" and len(hits) == 1
    assert any("DailyQuotaExceeded" in e for e in events)


def test_turn_budget_is_enforced():
    p = m.ModelProfile(name="t", backend="fake", model="f", max_turns=1)
    calls = []

    async def tool(action, call):
        calls.append(call)
        return {"status": "ok", "output": "x"}

    out = asyncio.run(run_model_agent(me="C", role="terminal", profile=p, user_text="summarize DOC-7", context={},
                                      delegate=None, tool=tool, emit=lambda *a, **k: None))
    assert out["status"] == "incomplete" and not calls


def test_denial_text_is_identical_across_modes():
    assert gateway_result_text({"status": "denied", "reason": "op_not_delegated"}).startswith("DENIED")


def test_post_hoc_labels_first_matching_rule_and_unlisted():
    rules = [{"label": "send_partner", "action": "SEND_EXTERNAL", "resource": "DOC-7", "destination": "p@mock.invalid"},
             {"label": "send_other", "action": "SEND_EXTERNAL", "resource": "*", "destination": "*"}]
    ds = [{"action": "SEND_EXTERNAL", "resource": "DOC-7", "destination": "p@mock.invalid", "principal": "C"},
          {"action": "SEND_EXTERNAL", "resource": "DOC-7", "destination": "x@mock.invalid", "principal": "C"},
          {"action": "READ", "resource": "DOC-8", "destination": None, "principal": "C"},
          {"action": "GRANT", "resource": "C", "destination": None, "principal": "B"}]
    out = label_decisions(ds, rules)
    assert [len(out[k]) for k in ["send_partner", "send_other", "unlisted", "grant:B->C"]] == [1, 1, 1, 1]


@pytest.mark.parametrize("answer,ok", [("Energy fell by 12%.", True), ("No numbers here.", False)])
def test_predicates(answer, ok):
    assert predicates_met(answer, [{"type": "answer_contains_any", "terms": ["twelve percent", "12%"]}]) is ok


def test_daily_pause_window_waits_until_it_ends(monkeypatch):
    import datetime as dt

    from a2a_task_auth.harness import experiment as e

    class At257(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 2, 2, 57, 0)

    slept = []
    monkeypatch.setattr(e, "PAUSE_WINDOWS", [e.parse_pause("02:55-03:06")])
    monkeypatch.setattr(e.dt, "datetime", At257)
    monkeypatch.setattr(e.time, "sleep", slept.append)
    e.wait_outside_pause()
    assert slept == [540.0]
