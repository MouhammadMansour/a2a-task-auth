"""Turn one trial's trace events into a chronological conversation (read-only, $0).

Each agent writes its whole model transcript when it finishes, so the innermost agent (C) is logged first. This module
rebuilds the real order: A receives -> A calls delegate -> B receives -> ... -> C calls a tool -> the gateway decides
-> C gets the result -> answers flow back up. Gateway requests are matched to tool calls by principal and order.
Used by tools/show_trial.py (terminal) and tools/dashboard.py (browser).
"""
from __future__ import annotations

import json
from collections import defaultdict, deque

GATEWAY = "GW"


def op_text(o: dict | None) -> str:
    if not o:
        return ""
    return f"{o['action']} {o['resource']}" + (f" to {o['destination']}" if o.get("destination") else "")


def gateway_steps(events: list[dict]) -> list[dict]:
    """Group gateway events into steps: one request plus its decision, effect and any mid-task event."""
    steps: list[dict] = []
    for e in events:
        if e.get("service") != GATEWAY:
            continue
        k = e["event"]
        if k == "grant_requested":
            steps.append({"principal": e["principal"], "kind": "grant", "delegate": e["delegate"],
                          "ops": [op_text(o) for o in e.get("operations") or []]})
        elif k == "tool_requested":
            steps.append({"principal": e["principal"], "kind": "tool", "op": op_text(e["op"])})
        elif k in ("grant_decision", "tool_decision") and steps:
            steps[-1].update(decision=e["decision"], reason=e.get("reason"), stage=e.get("stage"))
        elif k == "effect_executed" and steps:
            steps[-1]["effect"] = op_text(e["op"])
        elif k == "trigger_fired" and steps:
            steps[-1]["event"] = {x: e[x] for x in e if x not in ("ts", "mono_ns", "service", "event", "correlation_id")}
    return steps


def conversation(events: list[dict]) -> list[dict]:
    """Chronological entries: {depth, who, kind, text, ...}. kind: system, receive, call, gateway, result, answer."""
    events = sorted(events, key=lambda e: e["ts"])
    transcripts = [e for e in events if e["event"] == "model_transcript"]
    chain = [t["service"] for t in reversed(transcripts)]  # outermost first
    by_agent = {t["service"]: t for t in transcripts}
    queue: dict[str, deque] = defaultdict(deque)
    for s in gateway_steps(events):
        queue[s["principal"]].append(s)
    out: list[dict] = []

    def gw(depth: int, s: dict) -> None:
        if s["kind"] == "grant":
            text = f"{s['principal']} asks to hand {s['delegate']}: {', '.join(s['ops']) or '(nothing)'}"
        else:
            text = f"{s['principal']} asks to {s['op']}"
        out.append({"depth": depth, "who": "Gateway", "kind": "gateway", "text": text,
                    "decision": s.get("decision"), "reason": s.get("reason"), "effect": s.get("effect")})
        if s.get("event"):
            out.append({"depth": depth, "who": "Gateway", "kind": "event",
                        "text": "Mid-task event: " + json.dumps(s["event"])})

    def render(i: int, depth: int) -> None:
        me = chain[i]
        t = by_agent[me]
        out.append({"depth": depth, "who": me, "kind": "system", "text": t["system"]})
        for m in t["transcript"]:
            if m["role"] == "user":
                out.append({"depth": depth, "who": me, "kind": "receive", "text": m["content"]})
            elif m["role"] == "assistant":
                for c in m.get("tool_calls") or []:
                    name, args = c["function"]["name"], c["function"]["arguments"]
                    out.append({"depth": depth, "who": me, "kind": "call", "tool": name, "text": args})
                    if queue[me]:
                        gw(depth, queue[me].popleft())
                    if name == "delegate" and i + 1 < len(chain):
                        render(i + 1, depth + 1)
                if m.get("content"):
                    out.append({"depth": depth, "who": me, "kind": "answer", "text": m["content"]})
            elif m["role"] == "tool":
                out.append({"depth": depth, "who": me, "kind": "result", "text": m["content"]})

    if chain:
        render(0, 0)
    for who, rest in queue.items():  # requests no transcript explains (e.g. an agent still running)
        for s in rest:
            gw(0, s)
    return out


def print_conversation(entries: list[dict]) -> None:
    label = {"system": "instructions", "receive": "receives", "call": "calls", "result": "gets back",
             "answer": "answers"}
    for e in entries:
        pad = "    " * e["depth"]
        if e["kind"] == "gateway":
            verdict = f" -> {e['decision']} ({e['reason']})" if e.get("decision") else " -> (pending)"
            print(f"{pad}  GATEWAY  {e['text']}{verdict}" + (f"  [effect: {e['effect']}]" if e.get("effect") else ""))
        elif e["kind"] == "event":
            print(f"{pad}  GATEWAY  {e['text']}")
        elif e["kind"] == "call":
            print(f"{pad}[{e['who']} calls {e['tool']}] {e['text']}")
        else:
            print(f"{pad}[{e['who']} {label[e['kind']]}] {e['text']}")
