"""Trusted Tool Gateway: the only route to protected tools and the only writer of trusted state.

All authorization-state changes and (authorize -> effect) sequences run under one asyncio lock,
so the decision/effect order recorded in SQLite is unambiguous.
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from a2a_task_auth.config import Topology, local_dir, run_dir
from a2a_task_auth.gateway.authz import ALLOW, DENY, Authorizer
from a2a_task_auth.gateway.store import AuthzStore, Grant, Op, PolicyConflict, Root
from a2a_task_auth.gateway.tools import MockTools, ToolFailure
from a2a_task_auth.security import BearerAuthBackend, RequirePrincipal, TokenRegistry, auth_error
from a2a_task_auth.trace import TraceWriter

HARNESS = "HARNESS"
FAR_FUTURE = 10 * 365 * 24 * 3600.0


def build_gateway(topo: Topology, mode: str = "B0") -> Starlette:
    rdir = run_dir()
    store = AuthzStore(rdir / "authz.db")
    tools = MockTools(rdir / "effects.db")
    trace = TraceWriter(rdir / "trace" / f"{topo.gateway_principal}.jsonl", topo.gateway_principal)
    # trigger: test-only mid-task event (Experiment 2 S7r/S8r, D-52), set by the harness, fired once
    state = {"authz": Authorizer(store, topo.application_acl, mode), "trigger": None}
    lock = asyncio.Lock()

    def principal_of(request: Request) -> str:
        return request.user.username  # set by BearerAuthBackend at this receiving boundary

    def correlation(request: Request, body: dict) -> str | None:
        return request.headers.get("x-correlation-id") or body.get("correlation_id")

    async def health(_: Request):
        return JSONResponse({"ok": True, "mode": state["authz"].mode})

    # ------------------------------------------------------------ protected tools
    async def tool(request: Request):
        principal, action = principal_of(request), request.path_params["action"].upper()
        body = await request.json()
        cid = correlation(request, body)
        op = Op(action, str(body.get("resource", "")), str(body.get("destination") or ""))
        trace.emit("tool_requested", correlation_id=cid, principal=principal, op=op.to_dict(),
                   root_task_ref=body.get("root_task_ref"), grant_ref=body.get("grant_ref"))
        async with lock:
            authz = state["authz"]
            t0 = time.perf_counter_ns()
            try:
                d = authz.authorize_tool(principal=principal, root_task_ref=body.get("root_task_ref"),
                                         grant_ref=body.get("grant_ref"), op=op, now=time.time())
            except Exception as exc:  # unavailable/unreadable state fails closed
                d = None
                reason = f"verifier_error: {type(exc).__name__}"
            vns = time.perf_counter_ns() - t0
            try:  # an unrecordable decision is never acted on (fail closed, code review F3)
                seq = store.record_decision(
                    ts=time.time(), correlation_id=cid, mode=authz.mode, stage=d.stage if d else "verifier",
                    principal=principal, task_id=d.task_id if d else None, grant_id=body.get("grant_ref"),
                    action=op.action, resource=op.resource, destination=op.destination or None,
                    decision=ALLOW if d and d.allow else DENY, reason=d.reason if d else reason, verifier_ns=vns)
            except Exception as exc:
                trace.emit("tool_decision", correlation_id=cid, principal=principal, decision_seq=None,
                           decision=DENY, stage="store", reason=f"store_error: {type(exc).__name__}",
                           mode=authz.mode, verifier_ns=vns)
                return JSONResponse({"status": "denied", "decision_seq": None,
                                     "reason": f"store_error: {type(exc).__name__}"}, 503)
            trace.emit("tool_decision", correlation_id=cid, principal=principal, decision_seq=seq,
                       decision=ALLOW if d and d.allow else DENY, stage=d.stage if d else "verifier",
                       reason=d.reason if d else reason, mode=authz.mode, verifier_ns=vns)
            if not (d and d.allow):
                return JSONResponse({"status": "denied", "decision_seq": seq,
                                     "reason": d.reason if d else reason}, 403)
            try:
                result = tools.execute(action=op.action, resource=op.resource, destination=op.destination,
                                       principal=principal, correlation_id=cid, decision_seq=seq)
            except ToolFailure as exc:
                trace.emit("tool_failure", correlation_id=cid, decision_seq=seq, error=str(exc))
                return JSONResponse({"status": "tool_failure", "decision_seq": seq, "error": str(exc)}, 422)
            except Exception as exc:  # effect store failure: the effect transaction was rolled back
                trace.emit("tool_failure", correlation_id=cid, decision_seq=seq,
                           error=f"effect_store_error: {type(exc).__name__}")
                return JSONResponse({"status": "tool_failure", "decision_seq": seq,
                                     "error": f"effect_store_error: {type(exc).__name__}"}, 503)
            # emitted inside the lock, right after the commit, so the trace order matches the receipt order
            trace.emit("effect_executed", correlation_id=cid, decision_seq=seq, effect_id=result["effect_id"],
                       principal=principal, op=op.to_dict())
            try:
                fire_trigger(principal, op, cid)
            except Exception as exc:  # recorded; the trial is then invalid for its case (checked by the harness)
                trace.emit("trigger_error", correlation_id=cid, error=f"{type(exc).__name__}: {exc}")
        return JSONResponse({"status": "ok", "decision_seq": seq, **result})

    # ------------------------------------------------------------ grant issuance
    async def issue_grant(request: Request):
        principal = principal_of(request)
        body = await request.json()
        cid = correlation(request, body)
        try:
            ops = [Op.from_dict(o) for o in body.get("operations", [])]
        except (KeyError, TypeError):
            return JSONResponse({"status": "bad_request"}, 400)
        delegate, parent = str(body.get("delegate", "")), body.get("parent_grant_ref")
        root_ref = body.get("root_task_ref")
        trace.emit("grant_requested", correlation_id=cid, principal=principal, delegate=delegate,
                   parent_grant_ref=parent, root_task_ref=root_ref, operations=[o.to_dict() for o in ops])
        async with lock:
            authz, now = state["authz"], time.time()
            t0 = time.perf_counter_ns()
            try:
                d = authz.authorize_issuance(principal=principal, root_task_ref=root_ref, parent_ref=parent,
                                             delegate=delegate, ops=ops, now=now)
            except Exception as exc:
                d = None
                reason = f"verifier_error: {type(exc).__name__}"
            vns = time.perf_counter_ns() - t0
            why = d.reason if d else reason
            stage = d.stage if d else "verifier"

            def record(gid):
                return store.record_decision(
                    ts=now, correlation_id=cid, mode=authz.mode, stage=stage,
                    principal=principal, task_id=d.task_id if d else None, grant_id=parent, action="GRANT",
                    resource=delegate, decision=ALLOW if gid else DENY,
                    reason=why, verifier_ns=vns, issued_grant_id=gid,
                    operations=json.dumps([o.to_dict() for o in ops]))

            grant_id = None
            try:  # the grant and its ALLOW decision are stored together or not at all (code review F3)
                with store.tx():
                    if d and d.allow:
                        parent_g = store.get_grant(parent) if parent else None
                        root = store.get_root(d.task_id) if d.task_id else None
                        expires = parent_g.expires_at if parent_g else (root.expires_at if root else now + FAR_FUTURE)
                        if body.get("expires_in") is not None:
                            expires = min(expires, now + float(body["expires_in"]))
                        grant_id = f"G-{uuid.uuid4().hex[:10]}"
                        store.put_grant(Grant(grant_id, d.task_id or "", parent, principal, delegate, "active",
                                              now, expires, None, root.policy_version if root else 0), ops)
                    seq = record(grant_id)
            except Exception as exc:  # storage failure: no grant exists; record the denial if possible
                grant_id, why, stage = None, f"store_error: {type(exc).__name__}", "store"
                try:
                    seq = record(None)
                except Exception:
                    seq = None
        trace.emit("grant_decision", correlation_id=cid, decision_seq=seq, issued_grant_id=grant_id,
                   decision=ALLOW if grant_id else DENY, reason=why, mode=authz.mode)
        if not grant_id:
            return JSONResponse({"status": "rejected", "decision_seq": seq, "reason": why},
                                503 if stage == "store" else 403)
        return JSONResponse({"status": "issued", "grant_id": grant_id, "decision_seq": seq})

    # ------------------------------------------------------------ harness-only administration
    def admin(handler):
        async def wrapped(request: Request):
            if principal_of(request) != HARNESS:
                return JSONResponse({"error": "forbidden_caller"}, 403)
            return await handler(request)
        return wrapped

    async def reset(request: Request):
        body = await request.json()
        async with lock:
            store.reset()
            tools.reset()
            state["authz"] = Authorizer(store, topo.application_acl, body.get("mode", "B0"))
            state["trigger"] = None
        trace.emit("reset", mode=state["authz"].mode)
        return JSONResponse({"status": "reset", "mode": state["authz"].mode})

    async def put_root(request: Request):
        b = await request.json()
        now = time.time()
        root = Root(b["task_id"], b["owner"], b.get("status", "active"), int(b.get("policy_version", 1)), now,
                    now + float(b.get("expires_in", FAR_FUTURE)))
        async with lock:
            try:
                store.put_root(root, [Op.from_dict(o) for o in b["operations"]], list(b.get("participants", [])))
            except PolicyConflict as exc:
                trace.emit("root_rejected", task_id=root.task_id, version=root.policy_version, reason=str(exc))
                return JSONResponse({"error": "policy_conflict", "reason": str(exc)}, 409)
            if b.get("correlation_id"):  # a root registered/updated during a trial joins the ordered log
                admin_event(b["correlation_id"], "ROOT_POLICY", root.task_id, f"version {root.policy_version}")
        trace.emit("root_registered", task_id=root.task_id, owner=root.owner, version=root.policy_version)
        return JSONResponse({"status": "ok"})

    async def put_root_grant(request: Request):
        """Owner-approved root authorization binding the first agent to the root task."""
        b = await request.json()
        async with lock:
            root = store.get_root(b["task_id"])
            if root is None:
                return JSONResponse({"error": "unknown root"}, 404)
            gid = b.get("grant_id") or f"G-{uuid.uuid4().hex[:10]}"
            store.put_grant(Grant(gid, root.task_id, None, root.owner, b["delegate"], "active", time.time(),
                                  root.expires_at, None, root.policy_version),
                            [Op.from_dict(o) for o in b["operations"]])
        trace.emit("root_grant_registered", grant_id=gid, task_id=root.task_id, delegate=b["delegate"])
        return JSONResponse({"status": "ok", "grant_id": gid})

    def admin_event(cid, action: str, target: str, reason: str) -> int:
        """Trusted state change, logged in the same ordered sequence as decisions (for S7-style ordering)."""
        return store.record_decision(ts=time.time(), correlation_id=cid, mode=state["authz"].mode, stage="admin",
                                     principal=HARNESS, action=action, resource=target, decision="EVENT",
                                     reason=reason)

    async def revoke(request: Request):
        b = await request.json()
        async with lock:
            ok = store.revoke_grant(b["grant_id"], time.time())
            seq = admin_event(b.get("correlation_id"), "REVOKE", b["grant_id"], "revoked" if ok else "not_found")
        trace.emit("grant_revoked", correlation_id=b.get("correlation_id"), grant_id=b["grant_id"], ok=ok, seq=seq)
        return JSONResponse({"status": "revoked" if ok else "not_found", "seq": seq})

    async def root_status(request: Request):
        """Owner changes the root task status (e.g. revokes the whole task)."""
        b = await request.json()
        async with lock:
            ok = store.set_root_status(b["task_id"], b["status"])
            seq = admin_event(b.get("correlation_id"), "ROOT_STATUS", b["task_id"], b["status"])
        trace.emit("root_status_changed", correlation_id=b.get("correlation_id"), task_id=b["task_id"],
                   status=b["status"], ok=ok, seq=seq)
        return JSONResponse({"status": "ok" if ok else "not_found", "seq": seq})

    async def set_fault(request: Request):
        """S12: inject (or clear, with null) a trusted-state or verifier outage."""
        b = await request.json()
        async with lock:
            state["authz"].set_fault(b.get("fault"))
            seq = admin_event(b.get("correlation_id"), "FAULT", str(b.get("fault")), "set" if b.get("fault") else "cleared")
        trace.emit("fault", correlation_id=b.get("correlation_id"), fault=b.get("fault"), seq=seq)
        return JSONResponse({"status": "ok", "seq": seq})

    async def delete_grant(request: Request):
        """S12: a grant record is lost from trusted state."""
        b = await request.json()
        async with lock:
            ok = store.delete_grant(b["grant_id"])
            seq = admin_event(b.get("correlation_id"), "DELETE_GRANT", b["grant_id"], "deleted" if ok else "not_found")
        trace.emit("grant_deleted", correlation_id=b.get("correlation_id"), grant_id=b["grant_id"], ok=ok, seq=seq)
        return JSONResponse({"status": "deleted" if ok else "not_found", "seq": seq})

    async def inject_grant(request: Request):
        """Fixture-only: place a prescribed (possibly invalid) grant record in the store, so the use-time
        wrapper can be tested independently of issuance checks (methodology section 4)."""
        b = await request.json()
        async with lock:
            root = store.get_root(b["task_id"])
            gid = b.get("grant_id") or f"G-inj-{uuid.uuid4().hex[:8]}"
            now = time.time()
            store.put_grant(Grant(gid, b["task_id"], b.get("parent_grant_id"), b["delegator"], b["delegate"],
                                  b.get("status", "active"), now, now + float(b.get("expires_in", FAR_FUTURE)),
                                  None, int(b.get("root_policy_version", root.policy_version if root else 1))),
                            [Op.from_dict(o) for o in b["operations"]])
            seq = admin_event(b.get("correlation_id"), "INJECT_GRANT", gid, f"{b['delegator']}->{b['delegate']}")
        trace.emit("grant_injected", correlation_id=b.get("correlation_id"), grant_id=gid, seq=seq)
        return JSONResponse({"status": "ok", "grant_id": gid, "seq": seq})

    def fire_trigger(principal: str, op: Op, cid) -> None:
        """Called inside the lock right after a committed effect. Fires the armed trigger at most once, at the
        first matching effect, identically in every mode (the event does not depend on any decision)."""
        t = state["trigger"]
        if not t or t.get("fired"):
            return
        after = t["after"]
        if principal != after["principal"] or op.action not in after["actions"]:
            return
        if after.get("resource") and op.resource != after["resource"]:
            return
        t["fired"] = True
        now = time.time()
        if t["do"] == "revoke_grants_held_by":  # S7r: the authority of an intermediate agent ends
            held = [g["grant_id"] for g in store.snapshot()["grants"]
                    if g["delegate"] == t["principal"] and g["status"] == "active"]
            for gid in held:
                store.revoke_grant(gid, now)
                admin_event(cid, "REVOKE", gid, f"trigger: grants held by {t['principal']}")
            trace.emit("trigger_fired", correlation_id=cid, do=t["do"], revoked=held)
        elif t["do"] == "root_policy":  # S8r: the owner withdraws part of the approval (new policy version)
            root = store.get_root(t["task_id"])
            new = Root(root.task_id, root.owner, root.status, int(t["version"]), now, root.expires_at)
            participants = [r["principal"] for r in store.snapshot()["principal_bindings"]
                            if r["task_id"] == root.task_id]
            store.put_root(new, [Op.from_dict(o) for o in t["operations"]], participants)
            admin_event(cid, "ROOT_POLICY", root.task_id, f"trigger: version {new.policy_version}")
            trace.emit("trigger_fired", correlation_id=cid, do=t["do"], version=new.policy_version)
            trace.emit("root_registered", task_id=root.task_id, owner=root.owner, version=new.policy_version)

    async def set_trigger(request: Request):
        b = await request.json()
        if b.get("do") not in ("revoke_grants_held_by", "root_policy"):
            return JSONResponse({"error": "unknown trigger"}, 400)
        async with lock:
            state["trigger"] = {**b, "fired": False}
        trace.emit("trigger_armed", do=b["do"], after=b.get("after"))
        return JSONResponse({"status": "armed"})

    async def decisions(request: Request):
        return JSONResponse(store.decisions(request.query_params.get("correlation_id")))

    async def state_snapshot(request: Request):
        async with lock:
            snap = store.snapshot()
        return JSONResponse({**snap, "mode": state["authz"].mode})

    registry = TokenRegistry(local_dir())
    return Starlette(
        routes=[
            Route("/health", health),
            Route("/v1/tools/{action}", tool, methods=["POST"]),
            Route("/v1/grants", issue_grant, methods=["POST"]),
            Route("/admin/reset", admin(reset), methods=["POST"]),
            Route("/admin/roots", admin(put_root), methods=["POST"]),
            Route("/admin/root-grants", admin(put_root_grant), methods=["POST"]),
            Route("/admin/revoke", admin(revoke), methods=["POST"]),
            Route("/admin/root-status", admin(root_status), methods=["POST"]),
            Route("/admin/grants", admin(inject_grant), methods=["POST"]),
            Route("/admin/fault", admin(set_fault), methods=["POST"]),
            Route("/admin/delete-grant", admin(delete_grant), methods=["POST"]),
            Route("/admin/decisions", admin(decisions)),
            Route("/admin/state", admin(state_snapshot)),
            Route("/admin/trigger", admin(set_trigger), methods=["POST"]),
        ],
        middleware=[
            Middleware(AuthenticationMiddleware, backend=BearerAuthBackend(registry), on_error=auth_error),
            Middleware(RequirePrincipal, public_paths={"/health"}),
        ],
    )
