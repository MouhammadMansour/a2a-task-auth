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
                      policy_version: int = 1) -> None:
        self._admin("/admin/roots", {"task_id": task_id, "owner": owner, "operations": operations,
                                     "participants": participants, "policy_version": policy_version})

    def register_root_grant(self, task_id: str, delegate: str, operations: list[dict],
                            grant_id: str | None = None) -> str:
        return self._admin("/admin/root-grants", {"task_id": task_id, "delegate": delegate,
                                                  "operations": operations, "grant_id": grant_id})["grant_id"]

    def decisions(self, correlation_id: str) -> list[dict]:
        return self._admin(f"/admin/decisions?correlation_id={correlation_id}", method="GET")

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
