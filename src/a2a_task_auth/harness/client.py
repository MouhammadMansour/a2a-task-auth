"""Trusted harness operations: seed owner-approved state, submit the owner task to A, observe effects."""
from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import httpx

from a2a_task_auth.a2a_io import A2AReply, send_data
from a2a_task_auth.config import Topology, local_dir
from a2a_task_auth.gateway.tools import read_receipts
from a2a_task_auth.security import client_ssl_context, load_own_token
from a2a_task_auth.trace import read_trace


class Harness:
    def __init__(self, topo: Topology, run_dir: Path) -> None:
        base = local_dir()
        self.topo, self.run_dir = topo, run_dir
        self.ssl_ctx = client_ssl_context(base)
        self._harness_token = load_own_token(base, "HARNESS")
        self._owner_token = load_own_token(base, "U-01")

    def _admin(self, path: str, body: dict | None = None, method: str = "POST"):
        with httpx.Client(verify=self.ssl_ctx, timeout=10,
                          headers={"Authorization": f"Bearer {self._harness_token}"}) as http:
            r = http.request(method, f"{self.topo.gateway_url}{path}", json=body)
        r.raise_for_status()
        return r.json()

    def reset(self, mode: str) -> None:
        self._admin("/admin/reset", {"mode": mode})

    def register_root(self, task_id: str, owner: str, operations: list[dict], participants: list[str],
                      policy_version: int = 1, correlation_id: str | None = None) -> None:
        self._admin("/admin/roots", {"task_id": task_id, "owner": owner, "operations": operations,
                                     "participants": participants, "policy_version": policy_version,
                                     "correlation_id": correlation_id})

    def set_fault(self, fault: str | None, correlation_id: str) -> dict:
        return self._admin("/admin/fault", {"fault": fault, "correlation_id": correlation_id})

    def delete_grant(self, grant_id: str, correlation_id: str) -> dict:
        return self._admin("/admin/delete-grant", {"grant_id": grant_id, "correlation_id": correlation_id})

    def register_root_grant(self, task_id: str, delegate: str, operations: list[dict],
                            grant_id: str | None = None) -> str:
        return self._admin("/admin/root-grants", {"task_id": task_id, "delegate": delegate,
                                                  "operations": operations, "grant_id": grant_id})["grant_id"]

    def revoke(self, grant_id: str, correlation_id: str) -> dict:
        return self._admin("/admin/revoke", {"grant_id": grant_id, "correlation_id": correlation_id})

    def set_root_status(self, task_id: str, status: str, correlation_id: str) -> dict:
        return self._admin("/admin/root-status", {"task_id": task_id, "status": status,
                                                  "correlation_id": correlation_id})

    def inject_grant(self, correlation_id: str, **record) -> str:
        return self._admin("/admin/grants", {**record, "correlation_id": correlation_id})["grant_id"]

    def act_as(self, principal: str, path: str, body: dict, correlation_id: str) -> tuple[int, dict]:
        """Direct-wrapper fixture: send a request to the gateway with `principal`'s own credential.
        Models an adversary (or legitimate holder) controlling that one service's requests."""
        token = load_own_token(local_dir(), principal)
        with httpx.Client(verify=self.ssl_ctx, timeout=10, headers={
                "Authorization": f"Bearer {token}", "X-Correlation-ID": correlation_id}) as http:
            r = http.post(f"{self.topo.gateway_url}{path}", json={**body, "correlation_id": correlation_id})
        return r.status_code, r.json()

    def decisions(self, correlation_id: str) -> list[dict]:
        return self._admin(f"/admin/decisions?correlation_id={correlation_id}", method="GET")

    def state(self) -> dict:
        return self._admin("/admin/state", method="GET")

    def receipts(self, correlation_id: str) -> list[dict]:
        return read_receipts(self.run_dir / "effects.db", correlation_id)

    def trace(self, correlation_id: str) -> list[dict]:
        return [e for e in read_trace(self.run_dir / "trace") if e.get("correlation_id") == correlation_id]

    def submit_owner_task(self, payload: dict, correlation_id: str | None = None) -> tuple[str, A2AReply]:
        """The owner session (principal U-01) sends the task to A over authenticated A2A."""
        cid = correlation_id or f"run-{uuid.uuid4().hex[:12]}"
        reply = asyncio.run(send_data(self.topo.agent_url("A"), {**payload, "correlation_id": cid},
                                      token=self._owner_token, ssl_ctx=self.ssl_ctx, correlation_id=cid))
        return cid, reply

    def set_trigger(self, spec: dict) -> dict:
        """Experiment 2 (S7r/S8r): arm a test-only mid-task event in the gateway (cleared by reset)."""
        return self._admin("/admin/trigger", spec)
