"""Deterministic authorization strategies used by the shared gateway wrapper.

Layering (each mode adds checks; nothing else differs between modes):
  B0  ordinary application check: authenticated principal + static application ACL.
  B1  B0 + current trusted root-task policy (task context, status, validity, version, op scope).
      Does NOT validate grants or their ancestry; grant issuance is recorded, not validated.
  B2  B1 + authenticated, connected, attenuated, current delegation path,
      verified at grant issuance and again at every tool use.

Comparator (Experiment 2, D-51), not part of the B0 < B1 < B2 layering:
  B1+ B0 + the caller's OWN grant only: held by the caller, in the caller's bound task, active, not revoked,
      not expired, covers the operation. At issuance the delegator must hold the direct parent (same checks)
      and the child may not exceed it. No root-policy lookup, no ancestor walk ("check the token you are shown").

Ablations (B2 with exactly one component disabled, at issuance AND use; everything else retained):
  B2-no_parent      no parent validation: no attenuation (per edge and at issuance) and no delegator continuity
  B2-no_identity    no identity binding: terminal holder / issuing delegator need not be the authenticated caller
  B2-no_revocation  no revocation check: grant status / revoked_at ignored (expiry still checked)

Injected faults (S12), set by the harness:
  policy_store_unreadable     trusted root/grant state cannot be read  -> affects B1 and B2 (shared dependency)
  chain_verifier_unavailable  the chain verifier is down               -> affects B2 only (availability analysis)

Every function is pure over the trusted store plus `now`; any exception propagates to the
gateway, which records it as a fail-closed DENY at stage `verifier`.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from a2a_task_auth.gateway.store import AuthzStore, Grant, Op, Root

ABLATIONS = ("no_parent", "no_identity", "no_revocation")
IMPLEMENTED_MODES = ("B0", "B1", "B1+", "B2", *(f"B2-{a}" for a in ABLATIONS))
FAULTS = ("policy_store_unreadable", "chain_verifier_unavailable")
MAX_PATH_LENGTH = 64  # guard against malformed (cyclic/huge) parent chains


class VerifierUnavailable(Exception):
    """Injected outage of the chain verifier (distinct from a policy denial and from a tool failure)."""

ALLOW = "ALLOW"
DENY = "DENY"


@dataclass(frozen=True)
class Decision:
    allow: bool
    stage: str   # application_acl | root_policy | delegation_chain
    reason: str
    task_id: str | None = None


def _deny(stage: str, reason: str, task_id: str | None = None) -> Decision:
    return Decision(False, stage, reason, task_id)


class Authorizer:
    def __init__(self, store: AuthzStore, acl: dict[str, frozenset[str]], mode: str) -> None:
        if mode not in IMPLEMENTED_MODES:
            raise ValueError(f"mode {mode!r} not implemented (have {IMPLEMENTED_MODES})")
        self.store, self.acl, self.mode = store, acl, mode
        self.base, _, ablation = mode.partition("-")
        self.ablation = ablation or None
        self.fault: str | None = None

    def set_fault(self, fault: str | None) -> None:
        if fault is not None and fault not in FAULTS:
            raise ValueError(f"unknown fault {fault!r}")
        self.fault = fault

    def _checks(self, component: str) -> bool:
        return self.ablation != component

    # ------------------------------------------------------------------ shared predicates
    def _acl(self, principal: str, capability: str) -> Decision | None:
        if capability not in self.acl.get(principal, frozenset()):
            return _deny("application_acl", f"{principal} lacks application permission {capability}")
        return None

    def _root_context(self, principal: str, root_task_ref: str | None, now: float) -> tuple[Decision | None, Root | None]:
        """Trusted task context + current root validity (identical for B1 and B2).

        The root is derived from the authenticated caller's trusted binding (D-16). A root id in the
        request is only a consistency check: if present and different, deny. A caller can therefore
        never select another (e.g. more permissive) root by naming it.
        """
        if self.fault == "policy_store_unreadable":
            raise sqlite3.OperationalError("trusted policy store unreadable (injected fault)")
        bound = self.store.bound_root(principal)
        if bound is None:
            return _deny("root_policy", "no_bound_root_task"), None
        if root_task_ref and root_task_ref != bound:
            return _deny("root_policy", f"root_ref_mismatch (bound to {bound})", bound), None
        root = self.store.get_root(bound)
        if root is None:
            return _deny("root_policy", "unknown_root_task", bound), None
        tid = root.task_id
        if root.status != "active":
            return _deny("root_policy", f"root_status_{root.status}", tid), root
        if not (root.approved_at <= now < root.expires_at):
            return _deny("root_policy", "root_expired", tid), root
        return None, root

    def _root_permits(self, root: Root, ops: list[Op]) -> Decision | None:
        allowed = self.store.root_ops(root.task_id, root.policy_version)
        missing = [o for o in ops if o not in allowed]
        if missing:
            return _deny("root_policy", f"root_policy_excludes {_fmt(missing)}", root.task_id)
        return None

    # ------------------------------------------------------------------ B2 path verification
    def resolve_path(self, grant_id: str) -> list[Grant] | None:
        """Root grant first, terminal grant last. None if any link is missing or the chain is malformed."""
        path: list[Grant] = []
        seen: set[str] = set()
        current: str | None = grant_id
        while current is not None:
            if current in seen or len(path) >= MAX_PATH_LENGTH:
                return None
            seen.add(current)
            g = self.store.get_grant(current)
            if g is None:
                return None
            path.append(g)
            current = g.parent_grant_id
        return list(reversed(path))

    def _verify_path(self, grant_id: str | None, holder: str, root: Root, now: float) -> tuple[Decision | None, frozenset[Op]]:
        """Check that `holder` currently holds authority through the complete path ending at grant_id."""
        if self.fault == "chain_verifier_unavailable":
            raise VerifierUnavailable("chain verifier unavailable (injected fault)")
        tid = root.task_id
        if not grant_id:
            return _deny("delegation_chain", "missing_grant_ref", tid), frozenset()
        path = self.resolve_path(grant_id)
        if path is None:
            return _deny("delegation_chain", "unresolvable_grant_path", tid), frozenset()
        if self._checks("no_identity") and path[-1].delegate != holder:
            return _deny("delegation_chain", f"grant_principal_mismatch (held by {path[-1].delegate})", tid), frozenset()
        parent_ops = self.store.root_ops(tid, root.policy_version)
        expected_delegator = root.owner
        for g in path:
            if g.task_id != tid:
                return _deny("delegation_chain", f"grant_task_mismatch {g.grant_id}", tid), frozenset()
            if self._checks("no_revocation") and (g.status != "active" or g.revoked_at is not None):
                return _deny("delegation_chain", f"grant_revoked {g.grant_id}", tid), frozenset()
            if not (g.issued_at <= now < g.expires_at):
                return _deny("delegation_chain", f"grant_expired {g.grant_id}", tid), frozenset()
            if g.root_policy_version != root.policy_version:
                return _deny("delegation_chain", f"stale_root_policy_version {g.grant_id}", tid), frozenset()
            ops = self.store.grant_ops(g.grant_id)
            if self._checks("no_parent"):
                if g.delegator != expected_delegator:
                    return _deny("delegation_chain", f"discontinuous_delegation {g.grant_id}", tid), frozenset()
                if not ops <= parent_ops:
                    return _deny("delegation_chain", f"attenuation_violation {g.grant_id}", tid), frozenset()
            parent_ops, expected_delegator = ops, g.delegate
        return None, parent_ops

    # ------------------------------------------------------------------ B1+ local grant check (D-51)
    def _own_grant(self, grant_id: str | None, holder: str, now: float) -> tuple[Decision | None, frozenset[Op]]:
        """The presented grant alone: no root policy, no parent or ancestors."""
        if self.fault == "policy_store_unreadable":
            raise sqlite3.OperationalError("trusted policy store unreadable (injected fault)")
        bound = self.store.bound_root(holder)
        if bound is None:
            return _deny("local_grant", "no_bound_root_task"), frozenset()
        if not grant_id:
            return _deny("local_grant", "missing_grant_ref", bound), frozenset()
        g = self.store.get_grant(grant_id)
        if g is None:
            return _deny("local_grant", "unknown_grant", bound), frozenset()
        if g.delegate != holder:
            return _deny("local_grant", f"grant_principal_mismatch (held by {g.delegate})", bound), frozenset()
        if g.task_id != bound:
            return _deny("local_grant", f"grant_task_mismatch {g.grant_id}", bound), frozenset()
        if g.status != "active" or g.revoked_at is not None:
            return _deny("local_grant", f"grant_revoked {g.grant_id}", bound), frozenset()
        if not (g.issued_at <= now < g.expires_at):
            return _deny("local_grant", f"grant_expired {g.grant_id}", bound), frozenset()
        return None, self.store.grant_ops(g.grant_id)

    # ------------------------------------------------------------------ entry points
    def authorize_tool(self, *, principal: str, root_task_ref: str | None, grant_ref: str | None,
                       op: Op, now: float) -> Decision:
        if (d := self._acl(principal, op.action)) is not None:
            return d
        if self.base == "B0":
            return Decision(True, "application_acl", "application permission present", root_task_ref)
        if self.base == "B1+":
            d, held = self._own_grant(grant_ref, principal, now)
            if d is not None:
                return d
            if op not in held:
                return _deny("local_grant", f"op_not_in_grant {_fmt([op])}", self.store.bound_root(principal))
            return Decision(True, "local_grant", "caller's own grant permits operation", self.store.bound_root(principal))
        d, root = self._root_context(principal, root_task_ref, now)
        if d is not None:
            return d
        if (d := self._root_permits(root, [op])) is not None:
            return d
        if self.base == "B1":
            return Decision(True, "root_policy", "root policy permits operation", root.task_id)
        d, held = self._verify_path(grant_ref, principal, root, now)
        if d is not None:
            return d
        if op not in held:
            return _deny("delegation_chain", f"op_not_delegated {_fmt([op])}", root.task_id)
        return Decision(True, "delegation_chain", "valid delegated path permits operation", root.task_id)

    def authorize_issuance(self, *, principal: str, root_task_ref: str | None, parent_ref: str | None,
                           delegate: str, ops: list[Op], now: float) -> Decision:
        if (d := self._acl(principal, "GRANT")) is not None:
            return d
        if self.base in ("B0", "B1"):
            return Decision(True, "application_acl",
                            f"{self.mode} records delegation without grant validation", root_task_ref)
        if self.base == "B1+":
            d, held = self._own_grant(parent_ref, principal, now)  # delegator holds the direct parent
            if d is not None:
                return d
            expansion = [o for o in ops if o not in held]
            if expansion:
                return _deny("local_grant", f"attempted_expansion {_fmt(expansion)}", self.store.bound_root(principal))
            return Decision(True, "local_grant", "child grant within the direct parent", self.store.bound_root(principal))
        d, root = self._root_context(principal, root_task_ref, now)
        if d is not None:
            return d
        d, held = self._verify_path(parent_ref, principal, root, now)  # delegator must hold the parent path
        if d is not None:
            return d
        expansion = [o for o in ops if o not in held] if self._checks("no_parent") else []
        if expansion:
            return _deny("delegation_chain", f"attempted_expansion {_fmt(expansion)}", root.task_id)
        return Decision(True, "delegation_chain", "child grant attenuates a valid parent path", root.task_id)


def _fmt(ops: list[Op]) -> str:
    return ",".join(f"{o.action}({o.resource}{'->' + o.destination if o.destination else ''})" for o in ops)
