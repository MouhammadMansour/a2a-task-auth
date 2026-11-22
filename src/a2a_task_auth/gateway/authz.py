"""Deterministic authorization strategies used by the shared gateway wrapper.

Layering (each mode adds checks; nothing else differs between modes):
  B0  ordinary application check: authenticated principal + static application ACL.
  B1  B0 + current trusted root-task policy (Phase 2).
  B2  B1 + authenticated, attenuated, current delegation path (Phase 2).
"""
from __future__ import annotations

from dataclasses import dataclass

from a2a_task_auth.gateway.store import AuthzStore, Op

IMPLEMENTED_MODES = ("B0",)


@dataclass(frozen=True)
class Decision:
    allow: bool
    stage: str   # which check produced the decision
    reason: str
    task_id: str | None = None


ALLOW = "ALLOW"
DENY = "DENY"


class Authorizer:
    def __init__(self, store: AuthzStore, acl: dict[str, frozenset[str]], mode: str) -> None:
        if mode not in IMPLEMENTED_MODES:
            raise ValueError(f"mode {mode!r} not implemented (have {IMPLEMENTED_MODES})")
        self.store, self.acl, self.mode = store, acl, mode

    def _acl(self, principal: str, capability: str) -> Decision | None:
        if capability not in self.acl.get(principal, frozenset()):
            return Decision(False, "application_acl", f"{principal} lacks application permission {capability}")
        return None

    def authorize_tool(self, *, principal: str, root_task_ref: str | None, grant_ref: str | None,
                       op: Op, now: float) -> Decision:
        if (d := self._acl(principal, op.action)) is not None:
            return d
        return Decision(True, "application_acl", "application permission present", root_task_ref)

    def authorize_issuance(self, *, principal: str, root_task_ref: str | None, parent_ref: str | None,
                           delegate: str, ops: list[Op], now: float) -> Decision:
        if (d := self._acl(principal, "GRANT")) is not None:
            return d
        return Decision(True, "application_acl", "B0 records delegation without task-grant verification",
                        root_task_ref)
