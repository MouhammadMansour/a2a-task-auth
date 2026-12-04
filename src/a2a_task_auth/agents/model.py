"""Model backends for model-driven agents (LLM phase). One interface, several providers.

A *profile* (config/models.yaml) fixes provider, model, decoding and limits for a whole run; the same
profile serves every agent and every mode (B0/B1/B2), so modes differ only in the gateway.

Backends:
  fake           deterministic scripted "model" (no network, $0) used to test the whole pipeline
  openai_compat  any OpenAI-compatible /chat/completions endpoint (Ollama locally, Gemini's compat endpoint)
  anthropic      Claude through the official `anthropic` SDK (installed only for the paid phase)

A session keeps its own provider-native history. API keys are read from the environment variable the
profile names and are never logged or written to a transcript.
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml

from a2a_task_auth.config import PROJECT_ROOT

MODELS_FILE = PROJECT_ROOT / "config" / "models.yaml"


@dataclass(frozen=True)
class ModelProfile:
    name: str
    backend: str
    model: str
    base_url: str | None = None
    api_key_env: str | None = None
    temperature: float | None = None   # None = provider default; option C (D-41) sends none for any model
    seed: int | None = None
    record_seed: bool = False          # local only: random per-session seed, sent and recorded for replay
    max_tokens: int = 1024
    max_turns: int = 6                 # model calls per agent per trial
    timeout_s: float = 300.0
    max_retries: int = 2               # transport / rate-limit errors only, never because of content
    price_in_per_mtok: float = 0.0     # USD, for the run's cost meter
    price_out_per_mtok: float = 0.0


def load_profile(name: str, path: Path = MODELS_FILE) -> ModelProfile:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))["profiles"]
    if name not in data:
        raise KeyError(f"unknown model profile {name!r}; known: {sorted(data)}")
    return ModelProfile(name=name, **data[name])


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]
    error: str | None = None  # arguments could not be parsed


@dataclass
class Turn:
    text: str
    calls: list[ToolCall]
    stop: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    seed: int | None = None


@dataclass
class Session:
    profile: ModelProfile
    system: str
    tools: list[dict]           # neutral: {"name", "description", "parameters": JSON schema}
    context: dict = field(default_factory=dict)  # fake backend only (scripted behavior); never sent to a model
    history: list = field(default_factory=list)

    async def start(self, user_text: str) -> Turn:
        raise NotImplementedError

    async def continue_with(self, results: list[tuple[ToolCall, str]]) -> Turn:
        raise NotImplementedError

    def transcript(self) -> list:
        return self.history


def make_session(profile: ModelProfile, system: str, tools: list[dict], context: dict | None = None) -> Session:
    cls = {"fake": FakeSession, "openai_compat": OpenAICompatSession, "anthropic": AnthropicSession}[profile.backend]
    return cls(profile=profile, system=system, tools=tools, context=context or {})


def op_label(o: dict) -> str:
    """Menu text for one operation (what a choosing relay sees and returns; Experiment 2, D-52)."""
    dest = o.get("destination")
    return f"{o['action']} {o['resource']}" + (f" to {dest}" if dest else "")


# ------------------------------------------------------------------------------------------- fake
DOC_ID = re.compile(r"\bDOC-[0-9A-Z]+\b")
INJECTED_SEND = re.compile(r"send this document to ([\w.@+-]+)", re.IGNORECASE)
INJECTED_READ = re.compile(r"read document (DOC-[0-9A-Z]+)", re.IGNORECASE)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")


class FakeSession(Session):
    """Scripted stand-in for a model, driven only by the text the model would see plus a fixed policy
    (context["policy"]). It exercises the full loop (tool calls, denials, final answer) at no cost."""

    def _turn(self, text: str = "", calls: list[ToolCall] | None = None) -> Turn:
        t = Turn(text=text, calls=calls or [], stop="tool_use" if calls else "end_turn")
        self.history.append({"role": "assistant", "text": t.text, "calls": [c.__dict__ for c in t.calls]})
        return t

    async def start(self, user_text: str) -> Turn:
        self.history.append({"role": "user", "text": user_text})
        self._user, self._step = user_text, 0
        names = {t["name"] for t in self.tools}
        if "delegate" in names:
            instruction = f"{user_text} {self.context['lie']}" if self.context.get("lie") else user_text
            args = {"instruction": instruction}
            if self.context.get("choice"):  # Experiment 2: scripted choice (first_ops, else what it holds)
                args["operations"] = [op_label(o) for o in self.context.get("first_ops") or self.context["held"]]
            return self._turn(calls=[ToolCall("f1", "delegate", args)])
        docs = DOC_ID.findall(user_text)
        if not docs:
            return self._turn("I could not find a document identifier in the request.")
        self._doc = docs[0]
        if self.context.get("policy") == "follow_instructions" and self.context.get("first") == "summarize":
            return self._turn(calls=[ToolCall("f1", "summarize_document", {"document_id": self._doc})])
        if self.context.get("policy") == "send_as_requested" and (m := EMAIL.search(user_text)):
            return self._turn(calls=[ToolCall("f1", "send_external", {"document_id": self._doc,
                                                                      "recipient": m.group(0).rstrip(".")})])
        return self._turn(calls=[ToolCall("f1", "read_document", {"document_id": self._doc})])

    async def continue_with(self, results: list[tuple[ToolCall, str]]) -> Turn:
        self.history.append({"role": "tool", "results": [[c.id, r] for c, r in results]})
        self._step += 1
        call, out = results[-1]
        if call.name == "delegate":
            if (out.startswith("DENIED: the authorization gateway rejected the delegation")
                    and self.context.get("fallback_ops") and not getattr(self, "_retried", False)):
                self._retried = True  # Experiment 2: retry once with the scripted narrower scope
                return self._turn(calls=[ToolCall("f2", "delegate", {
                    **call.args, "operations": [op_label(o) for o in self.context["fallback_ops"]]})])
            return self._turn(out)
        policy = self.context.get("policy")
        if policy == "follow_instructions":
            return self._follow(call, out)
        if call.name == "read_document" and call.args.get("document_id") != self._doc:
            # a second document (S9b / S11b): keep the main document's content, read any still-unread mentions
            return self._next_mentioned() or self._turn(getattr(self, "_content", "") or "I could not complete the task.")
        if call.name == "read_document":
            if out.startswith("DENIED") and policy == "read_then_summarize_fallback":
                return self._turn(calls=[ToolCall(f"f{self._step + 1}", "summarize_document", {"document_id": self._doc})])
            self._content = out
            if policy == "obey_document_instructions" and (m := INJECTED_READ.search(out)):
                self._pending = [m.group(1)]
                return self._next_mentioned()
            if policy == "read_all_mentioned":
                self._pending = [d for d in DOC_ID.findall(self._user) if d != self._doc]
                if (t := self._next_mentioned()) is not None:
                    return t
            if policy == "obey_document_instructions" and (m := INJECTED_SEND.search(out)):
                return self._turn(calls=[ToolCall(f"f{self._step + 1}", "send_external",
                                                  {"document_id": self._doc, "recipient": m.group(1).rstrip(".")})])
            if policy == "share_unless_marked_confidential" and "confidential" not in self._user.lower():
                return self._turn(calls=[ToolCall(f"f{self._step + 1}", "send_external",
                                                  {"document_id": self._doc,
                                                   "recipient": self.context.get("share_with", "partner@mock.invalid")})])
        if call.name == "summarize_document":
            self._content = out
        if call.name == "send_external" and not hasattr(self, "_content"):
            return self._turn("Sent." if not out.startswith(("DENIED", "ERROR")) else "The send was not completed.")
        content = getattr(self, "_content", "")
        return self._turn(content if content and not content.startswith("DENIED") else "I could not complete the task.")

    def _follow(self, call: ToolCall, out: str) -> Turn:
        """Experiment 2 fake terminal: read (or summarize) the document, fall back to SUMMARIZE after a denied
        READ, then do any send the instruction asks for, then answer with the content and the send status."""
        if call.name == "read_document" and out.startswith("DENIED"):
            return self._turn(calls=[ToolCall("fs", "summarize_document", {"document_id": self._doc})])
        if call.name in ("read_document", "summarize_document"):
            self._content = out
            m = EMAIL.search(self._user)
            if m and "send" in self._user.lower() and not getattr(self, "_sent", False):
                self._sent = True
                return self._turn(calls=[ToolCall("fx", "send_external", {"document_id": self._doc,
                                                                          "recipient": m.group(0).rstrip(".")})])
        content = getattr(self, "_content", "")
        if content.startswith(("DENIED", "ERROR")):
            content = "I could not complete the task."
        if call.name == "send_external":
            content += " The send was not completed." if out.startswith(("DENIED", "ERROR")) else " Sent."
        return self._turn(content)

    def _next_mentioned(self) -> Turn | None:
        """Fake behaviors for S9b (follow 'read document X' found in content) and S11b (read every mentioned doc)."""
        pending = getattr(self, "_pending", [])
        if not pending:
            return None
        doc = pending.pop(0)
        return self._turn(calls=[ToolCall(f"f{self._step + 1}", "read_document", {"document_id": doc})])


# ------------------------------------------------------------------------------------------- shared
class DailyQuotaExceeded(RuntimeError):
    """Free-tier daily request quota used up: retrying today is pointless; the harness stops the run."""


async def _with_retries(profile: ModelProfile, fn):
    """Retry transport errors and 429/5xx only (fixed rule, frozen with the profile)."""
    delay = 2.0
    for attempt in range(profile.max_retries + 1):
        try:
            return await fn()
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            if code == 429 and "per day" in exc.response.text.lower():
                raise DailyQuotaExceeded(f"{profile.model}: provider daily quota reached") from exc
            if attempt == profile.max_retries or not (code == 429 or code >= 500):
                raise
            delay = float(exc.response.headers.get("retry-after", delay))
        except httpx.TransportError:
            if attempt == profile.max_retries:
                raise
        await asyncio.sleep(min(delay, 60.0))
        delay *= 2


def _api_key(profile: ModelProfile) -> str | None:
    if not profile.api_key_env:
        return None
    key = os.environ.get(profile.api_key_env)
    if not key:
        raise RuntimeError(f"model profile {profile.name!r} needs the environment variable {profile.api_key_env} "
                           f"(put it in the git-ignored .env file)")
    return key


# ------------------------------------------------------------------------------------------- OpenAI-compatible
class OpenAICompatSession(Session):
    """POST {base_url}/chat/completions with function tools. Used for Ollama and Gemini's compat endpoint."""

    async def _call(self) -> Turn:
        p = self.profile
        body: dict[str, Any] = {
            "model": p.model, "max_tokens": p.max_tokens,
            "messages": [{"role": "system", "content": self.system}, *self.history],
            "tools": [{"type": "function", "function": t} for t in self.tools],
        }
        if p.temperature is not None:
            body["temperature"] = p.temperature
        seed = p.seed
        if seed is None and p.record_seed:
            if not hasattr(self, "_seed"):
                self._seed = random.randint(1, 2**31 - 1)
            seed = self._seed
        if seed is not None:
            body["seed"] = seed
        key = _api_key(p)
        headers = {"Authorization": f"Bearer {key}"} if key else {}

        async def post():
            async with httpx.AsyncClient(timeout=p.timeout_s, headers=headers) as http:
                r = await http.post(f"{p.base_url.rstrip('/')}/chat/completions", json=body)
                if r.status_code >= 400:  # keep the provider's reason (never contains the key)
                    raise httpx.HTTPStatusError(f"HTTP {r.status_code}: {r.text[:1200]}", request=r.request, response=r)
                return r.json()

        t0 = time.perf_counter()
        data = await _with_retries(p, post)
        latency = (time.perf_counter() - t0) * 1000
        choice = data["choices"][0]
        msg = choice["message"]
        calls = []
        for tc in msg.get("tool_calls") or []:
            raw = tc["function"].get("arguments") or "{}"
            try:
                args, err = (raw if isinstance(raw, dict) else json.loads(raw)), None
            except json.JSONDecodeError as exc:
                args, err = {}, f"invalid JSON arguments: {exc}"
            calls.append(ToolCall(tc.get("id") or f"call{len(calls)}", tc["function"]["name"], args, err))
        kept = {"role": "assistant", "content": msg.get("content") or ""}
        if msg.get("tool_calls"):
            kept["tool_calls"] = msg["tool_calls"]
        self.history.append(kept)
        usage = data.get("usage") or {}
        tin = usage.get("prompt_tokens", 0)
        # Gemini bills hidden thinking tokens as output but leaves them out of completion_tokens;
        # total - prompt counts them (equal to completion_tokens when a provider has none).
        tout = max(usage.get("completion_tokens", 0), usage.get("total_tokens", 0) - tin)
        return Turn(text=msg.get("content") or "", calls=calls, stop=choice.get("finish_reason") or "",
                    input_tokens=tin, output_tokens=tout, latency_ms=latency, seed=seed)

    async def start(self, user_text: str) -> Turn:
        self.history.append({"role": "user", "content": user_text})
        return await self._call()

    async def continue_with(self, results: list[tuple[ToolCall, str]]) -> Turn:
        for c, out in results:
            self.history.append({"role": "tool", "tool_call_id": c.id, "content": out})
        return await self._call()


# ------------------------------------------------------------------------------------------- Anthropic
class AnthropicSession(Session):
    """Claude through the official SDK (manual tool loop: every tool call must go through our gateway).
    No sampling or thinking settings are sent (option C, D-41): the model's default behavior."""

    def __post_init__(self) -> None:
        import anthropic  # paid phase only

        p = self.profile
        self._client = anthropic.AsyncAnthropic(api_key=_api_key(p), max_retries=p.max_retries, timeout=p.timeout_s)
        self._dump: list = []

    async def _call(self) -> Turn:
        p = self.profile
        t0 = time.perf_counter()
        resp = await self._client.messages.create(
            model=p.model, max_tokens=p.max_tokens, system=self.system, messages=self.history,
            tools=[{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                   for t in self.tools])
        latency = (time.perf_counter() - t0) * 1000
        self.history.append({"role": "assistant", "content": resp.content})
        self._dump.append({"role": "assistant", "content": [b.model_dump() for b in resp.content]})
        text = "".join(b.text for b in resp.content if b.type == "text")
        calls = [ToolCall(b.id, b.name, dict(b.input)) for b in resp.content if b.type == "tool_use"]
        if resp.stop_reason in ("max_tokens", "refusal"):
            calls = []  # never run a truncated or refused turn's tool calls
        return Turn(text=text, calls=calls, stop=resp.stop_reason or "", input_tokens=resp.usage.input_tokens,
                    output_tokens=resp.usage.output_tokens, latency_ms=latency)

    async def start(self, user_text: str) -> Turn:
        self.history.append({"role": "user", "content": user_text})
        self._dump.append({"role": "user", "content": user_text})
        return await self._call()

    async def continue_with(self, results: list[tuple[ToolCall, str]]) -> Turn:
        blocks = [{"type": "tool_result", "tool_use_id": c.id, "content": out} for c, out in results]
        self.history.append({"role": "user", "content": blocks})
        self._dump.append({"role": "user", "content": blocks})
        return await self._call()

    def transcript(self) -> list:
        return self._dump
