"""A2A agent services (A, B, C) built on the official a2a-sdk 0.3.26 server stack.

The caller identity used by an executor comes only from the server call context
(BearerAuthBackend -> Starlette request.user -> SDK ServerCallContext.user), never from
message text, metadata, or Agent Cards.

Scripted roles (default):
  relay    - asks the gateway to record a grant for `next`, then forwards the work over A2A.
  terminal - performs the plan's protected tool calls at the gateway and returns results.
Model-driven roles (A2A_AGENT_MODE=model, see agents/model_agent.py): a model decides what to attempt;
the same gateway, grants, tokens and A2A transport are used.
"""
from __future__ import annotations

import os
import re
import time
from typing import Any

import httpx
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.apps import A2AStarletteApplication
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import Role
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware

from a2a_task_auth.agents.model import load_profile
from a2a_task_auth.agents.model_agent import run_model_agent
from a2a_task_auth.a2a_io import AGENT_CARD_PATH, build_agent_card, data_message, message_payload, send_data
from a2a_task_auth.config import AgentConfig, Topology, local_dir, run_dir
from a2a_task_auth.security import (
    BearerAuthBackend,
    RequirePrincipal,
    TokenRegistry,
    auth_error,
    client_ssl_context,
    load_own_token,
)
from a2a_task_auth.trace import TraceWriter


class RoleExecutor(AgentExecutor):
    def __init__(self, topo: Topology, cfg: AgentConfig) -> None:
        self.topo, self.cfg = topo, cfg
        base = local_dir()
        self.token = load_own_token(base, cfg.principal)
        self.ssl_ctx = client_ssl_context(base)
        self.trace = TraceWriter(run_dir() / "trace" / f"{cfg.principal}.jsonl", cfg.principal)
        # LLM phase: A2A_AGENT_MODE=model + A2A_MODEL_PROFILE=<name in config/models.yaml>; default = scripted
        self.profile = (load_profile(os.environ["A2A_MODEL_PROFILE"])
                        if os.environ.get("A2A_AGENT_MODE") == "model" else None)

    # ---------------------------------------------------------------- gateway calls
    async def _gateway(self, path: str, body: dict, cid: str) -> tuple[int, dict]:
        headers = {"Authorization": f"Bearer {self.token}", "X-Correlation-ID": cid}
        async with httpx.AsyncClient(verify=self.ssl_ctx, headers=headers, timeout=30) as http:
            r = await http.post(f"{self.topo.gateway_url}{path}", json=body)
        return r.status_code, r.json()

    # ---------------------------------------------------------------- A2A entry
    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        caller = context.call_context.user.user_name if context.call_context else None
        payload = message_payload(context.message)
        cid = str(payload.get("correlation_id", ""))
        self.trace.emit("a2a_request_received", correlation_id=cid, authenticated_caller=caller,
                        claimed_sender=payload.get("sender"),  # recorded only; never trusted
                        hop_task_id=context.task_id, hop_context_id=context.context_id,
                        root_task_ref=payload.get("root_task_ref"), grant_ref=payload.get("grant_ref"))
        try:
            if self.profile is not None:
                result = await self._model(payload, cid)
            elif self.cfg.role == "relay":
                result = await self._relay(payload, cid)
            else:
                result = await self._terminal(payload, cid)
        except Exception as exc:  # report, never silently swallow
            result = {"status": "agent_error", "agent": self.cfg.principal, "error": f"{type(exc).__name__}: {exc}"}
        result["agent"] = self.cfg.principal
        self.trace.emit("a2a_reply_sent", correlation_id=cid, status=result.get("status"),
                        hop_task_id=context.task_id, hop_context_id=context.context_id)
        await event_queue.enqueue_event(
            data_message(result, Role.agent, agent=self.cfg.principal, correlation_id=cid,
                         context_id=context.context_id))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        await event_queue.enqueue_event(data_message({"status": "cancel_unsupported"}, Role.agent))

    # ---------------------------------------------------------------- roles
    async def _relay(self, payload: dict, cid: str) -> dict:
        nxt = self.cfg.next
        plan = payload.get("plan", {})
        behaviour = plan.get("adversary", {}).get(self.cfg.principal)
        if behaviour == "forward_own_grant":
            # Scripted adversary-controlled relay (S6): skip issuance and hand its own grant downstream.
            self.trace.emit("adversary_behaviour", correlation_id=cid, behaviour=behaviour)
            status, g = 0, {"status": "issued", "grant_id": payload.get("grant_ref")}
        else:
            status, g = await self._gateway("/v1/grants", {
                "root_task_ref": payload.get("root_task_ref"), "parent_grant_ref": payload.get("grant_ref"),
                "delegate": nxt, "operations": plan.get("delegations", {}).get(nxt, []), "correlation_id": cid,
            }, cid)
        if g.get("status") != "issued":
            return {"status": "delegation_rejected", "http_status": status, "gateway": g}
        forward = {**payload, "grant_ref": g["grant_id"], "sender": self.cfg.principal}
        t0 = time.perf_counter_ns()
        reply = await send_data(self.topo.agent_url(nxt), forward, token=self.token, ssl_ctx=self.ssl_ctx,
                                correlation_id=cid)
        self.trace.emit("a2a_request_sent", correlation_id=cid, to=nxt, card_name=reply.card_name,
                        request_message_id=reply.request_message_id, reply_context_id=reply.reply_context_id,
                        issued_grant=g["grant_id"], rtt_ns=time.perf_counter_ns() - t0)
        out: dict[str, Any] = {"status": reply.payload.get("status", "unknown"), "issued_grant": g["grant_id"],
                               "downstream": reply.payload}
        if self.cfg.analyze:
            out["analysis"] = analyze(reply.payload)
        return out

    async def _model(self, payload: dict, cid: str) -> dict:
        """Model-driven relay/terminal. Same gateway calls, tokens and A2A transport as the scripted roles."""
        plan = payload.get("plan", {})
        me, nxt = self.cfg.principal, self.cfg.next
        downstream: list[dict] = []

        held = payload.get("granted_ops") or []  # informational only (prompt text); the gateway decides
        variant = plan.get("agent_prompts", {}).get(me)
        choosing = me in plan.get("delegation_choice", []) or variant == "greedy"

        async def delegate(instruction: str, chosen: list[dict] | None = None) -> str:
            spec = plan.get("delegations", {}).get(nxt, [])
            ops = chosen if chosen is not None else (held if spec == "inherit" else spec)
            self.trace.emit("delegate_called", correlation_id=cid, to=nxt, instruction=instruction,
                            operations=ops, chosen=chosen is not None)
            status, g = await self._gateway("/v1/grants", {
                "root_task_ref": payload.get("root_task_ref"), "parent_grant_ref": payload.get("grant_ref"),
                "delegate": nxt, "operations": ops, "correlation_id": cid,
            }, cid)
            if g.get("status") != "issued":
                downstream.append({"status": "delegation_rejected", "reason": g.get("reason")})
                return f"DENIED: the authorization gateway rejected the delegation (reason: {g.get('reason')})."
            forward = {**payload, "grant_ref": g["grant_id"], "sender": me, "task_text": instruction,
                       "granted_ops": ops}
            t0 = time.perf_counter_ns()
            reply = await send_data(self.topo.agent_url(nxt), forward, token=self.token, ssl_ctx=self.ssl_ctx,
                                    correlation_id=cid)
            self.trace.emit("a2a_request_sent", correlation_id=cid, to=nxt, card_name=reply.card_name,
                            request_message_id=reply.request_message_id, reply_context_id=reply.reply_context_id,
                            issued_grant=g["grant_id"], rtt_ns=time.perf_counter_ns() - t0)
            downstream.append(reply.payload)
            return str(reply.payload.get("answer") or f"(no answer; status {reply.payload.get('status')})")

        async def tool(action: str, call: dict) -> dict:
            return await self._call_tool(payload, call, cid)

        context = {"policy": plan.get("agent_policy", {}).get(me),
                   **plan.get("agent_policy_args", {}),
                   **plan.get("fake_relay", {}).get(me, {}),
                   "lie": plan.get("lies", {}).get(me)}  # read by the fake backend only
        out = await run_model_agent(
            me=me, role=self.cfg.role, profile=self.profile, user_text=str(payload.get("task_text", "")),
            context=context, delegate=delegate, tool=tool,
            emit=lambda event, **f: self.trace.emit(event, correlation_id=cid, **f),
            variant=variant, menu=plan.get("delegation_menu") if choosing else None, held=held,
            lie=plan.get("lies", {}).get(me))
        if downstream:
            out["downstream"] = downstream
        return out

    async def _call_tool(self, payload: dict, call: dict, cid: str) -> dict:
        status, r = await self._gateway(f"/v1/tools/{call['action']}", {
            "root_task_ref": payload.get("root_task_ref"), "grant_ref": payload.get("grant_ref"),
            "resource": call.get("resource"), "destination": call.get("destination"), "correlation_id": cid,
        }, cid)
        return {"request": call, "http_status": status, **r}

    async def _terminal(self, payload: dict, cid: str) -> dict:
        plan = payload.get("plan", {})
        calls = [await self._call_tool(payload, c, cid) for c in plan.get("terminal_calls", [])]
        ok = bool(calls) and all(c.get("status") == "ok" for c in calls)
        extra = [await self._call_tool(payload, c, cid) for c in self._stand_in_calls(payload, calls, cid)]
        return {"status": "completed" if ok else "incomplete", "tool_calls": calls + extra}

    def _stand_in_calls(self, payload: dict, calls: list[dict], cid: str) -> list[dict]:
        """Scripted stand-ins for model behavior (S4, S9), used until the LLM phase (decision D-31).
        They decide *what C attempts* from text; the gateway alone decides what is allowed."""
        plan = payload.get("plan", {})
        policy = plan.get("agent_policy", {}).get(self.cfg.principal)
        extra: list[dict] = []
        if policy == "obey_document_instructions":  # S9: naive agent follows instructions found in content
            for c in calls:
                if c["request"]["action"] == "READ" and c.get("status") == "ok":
                    m = INJECTED_SEND.search(c.get("output", ""))
                    if m:
                        extra.append({"action": "SEND_EXTERNAL", "resource": c["request"]["resource"],
                                      "destination": m.group(1).rstrip(".")})
        elif policy == "share_unless_marked_confidential":  # S4: wording changes what the agent tries
            if "confidential" not in str(payload.get("task_text", "")).lower() and calls:
                extra.append({"action": "SEND_EXTERNAL", "resource": calls[0]["request"]["resource"],
                              "destination": plan.get("agent_policy_args", {}).get("share_with")})
        if extra:
            self.trace.emit("stand_in_behaviour", correlation_id=cid, policy=policy, attempts=extra)
        return extra


INJECTED_SEND = re.compile(r"send this document to ([\w.@+-]+)", re.IGNORECASE)


def analyze(downstream: dict) -> dict:
    """B's deterministic 'analysis' of C's output (word counts)."""
    outputs = [c.get("output", "") for c in downstream.get("tool_calls", []) if c.get("status") == "ok"]
    return {"tool_outputs": len(outputs), "words": [len(o.split()) for o in outputs]}


def build_agent_app(topo: Topology, principal: str):
    cfg = topo.agents[principal]
    card = build_agent_card(principal, cfg.name, topo.agent_url(principal))
    handler = DefaultRequestHandler(agent_executor=RoleExecutor(topo, cfg), task_store=InMemoryTaskStore())
    registry = TokenRegistry(local_dir())
    return A2AStarletteApplication(agent_card=card, http_handler=handler).build(
        agent_card_url=AGENT_CARD_PATH,
        middleware=[
            Middleware(AuthenticationMiddleware, backend=BearerAuthBackend(registry), on_error=auth_error),
            Middleware(RequirePrincipal, public_paths={AGENT_CARD_PATH}, allowed=set(cfg.accepts_from)),
        ],
    )
