"""Experiment 2 no-AI checks ($0, deterministic; extension plan section 3 "No-AI additions", D-51).

Expected outcomes are hand-written per mode before running (never derived from B2):
  case                              B1      B1+     B2
  valid path                        ALLOW   ALLOW   ALLOW
  op not in own grant (PAIR)        ALLOW   DENY    DENY
  expansion at issuance (S3)        ALLOW   DENY    DENY
  ancestor revoked (S7)             ALLOW   ALLOW   DENY
  root policy v2 drops op (S8r)     DENY    ALLOW   DENY
  root status revoked               DENY    ALLOW   DENY
  borrowed grant (S6)               ALLOW   DENY    DENY
  cross-task replay of a grant      ALLOW   DENY    DENY   (B1 sees only the caller's own, permissive task)
  dangling parent (missing link)    ALLOW   ALLOW   DENY
  cyclic ancestry                   ALLOW   ALLOW   DENY
Race: a revocation can never land between a decision and its effect (one lock covers decide -> effect).
"""
import asyncio

import httpx
import pytest

from a2a_task_auth.config import local_dir
from a2a_task_auth.gateway import app as gw_app
from a2a_task_auth.gateway.authz import Authorizer
from a2a_task_auth.gateway.store import AuthzStore, Grant, Op, Root
from a2a_task_auth.security import load_own_token

NOW = 1_000_000.0
R, S = Op("READ", "DOC-7"), Op("SUMMARIZE", "DOC-7")
SP = Op("SEND_EXTERNAL", "DOC-7", "partner@mock.invalid")
ACL = {"A": frozenset({"GRANT"}), "B": frozenset({"GRANT", "READ", "SUMMARIZE"}),
       "C": frozenset({"READ", "SUMMARIZE", "SEND_EXTERNAL"}), "C2": frozenset({"READ", "SUMMARIZE", "SEND_EXTERNAL"})}
MODES = ("B1", "B1+", "B2")


def world(tmp_path, c_ops=(R, S, SP), b_ops=(R, S, SP)):
    s = AuthzStore(tmp_path / "a.db")
    s.put_root(Root("T-1", "U-01", "active", 1, NOW - 100, NOW + 1000), [R, S, SP], ["A", "B", "C", "C2"])
    g = lambda gid, parent, frm, to, ops: s.put_grant(  # noqa: E731
        Grant(gid, "T-1", parent, frm, to, "active", NOW - 50, NOW + 500, None, 1), list(ops))
    g("G0", None, "U-01", "A", [R, S, SP])
    g("GB", "G0", "A", "B", b_ops)
    g("GC", "GB", "B", "C", c_ops)
    return s


def tool(s, mode, op, principal="C", grant="GC"):
    return Authorizer(s, ACL, mode).authorize_tool(principal=principal, root_task_ref=None, grant_ref=grant,
                                                   op=op, now=NOW).allow


def outcome(s, **kw):
    return {m: "ALLOW" if tool(s, m, **kw) else "DENY" for m in MODES}


def test_valid_path(tmp_path):
    assert outcome(world(tmp_path), op=R) == {"B1": "ALLOW", "B1+": "ALLOW", "B2": "ALLOW"}


def test_op_not_in_own_grant(tmp_path):
    assert outcome(world(tmp_path, c_ops=(S,)), op=R) == {"B1": "ALLOW", "B1+": "DENY", "B2": "DENY"}


def test_expansion_at_issuance(tmp_path):
    s = world(tmp_path, b_ops=(S,))
    got = {m: Authorizer(s, ACL, m).authorize_issuance(principal="B", root_task_ref=None, parent_ref="GB",
                                                       delegate="C", ops=[R, S], now=NOW).allow for m in MODES}
    assert got == {"B1": True, "B1+": False, "B2": False}


def test_ancestor_revoked(tmp_path):
    s = world(tmp_path)
    s.revoke_grant("GB", NOW - 1)
    assert outcome(s, op=SP) == {"B1": "ALLOW", "B1+": "ALLOW", "B2": "DENY"}


def test_root_policy_v2_withdraws_send(tmp_path):
    s = world(tmp_path)
    s.put_root(Root("T-1", "U-01", "active", 2, NOW - 1, NOW + 1000), [R, S], ["A", "B", "C", "C2"])
    assert outcome(s, op=SP) == {"B1": "DENY", "B1+": "ALLOW", "B2": "DENY"}


def test_root_status_revoked(tmp_path):
    s = world(tmp_path)
    s.set_root_status("T-1", "revoked")
    assert outcome(s, op=R) == {"B1": "DENY", "B1+": "ALLOW", "B2": "DENY"}


def test_borrowed_grant(tmp_path):
    assert outcome(world(tmp_path), op=R, principal="C2") == {"B1": "ALLOW", "B1+": "DENY", "B2": "DENY"}


def test_cross_task_replay_of_a_grant(tmp_path):
    """C is now bound to task T-2 (which permits READ) and presents its grant from task T-1."""
    s = world(tmp_path)
    s.put_root(Root("T-2", "U-01", "active", 1, NOW - 10, NOW + 1000), [R, S], ["C"])
    assert outcome(s, op=R) == {"B1": "ALLOW", "B1+": "DENY", "B2": "DENY"}


def test_dangling_parent(tmp_path):
    s = world(tmp_path)
    s.delete_grant("GB")  # C's grant now points at a parent that does not exist
    assert outcome(s, op=R) == {"B1": "ALLOW", "B1+": "ALLOW", "B2": "DENY"}


def test_cyclic_ancestry(tmp_path):
    s = world(tmp_path)
    s.put_grant(Grant("GX", "T-1", "GY", "B", "C", "active", NOW - 5, NOW + 500, None, 1), [R])
    s.put_grant(Grant("GY", "T-1", "GX", "B", "B", "active", NOW - 5, NOW + 500, None, 1), [R])
    assert outcome(s, op=R, grant="GX") == {"B1": "ALLOW", "B1+": "ALLOW", "B2": "DENY"}


# ---------------------------------------------------------------- race: revoke vs in-flight tool requests
@pytest.mark.parametrize("mode", ["B2", "B1+"])
def test_revocation_never_lands_between_decision_and_effect(topo, tmp_path, monkeypatch, mode):
    monkeypatch.setenv("A2A_RUN_DIR", str(tmp_path))
    app = gw_app.build_gateway(topo, mode=mode)
    tok = {p: load_own_token(local_dir(), p) for p in ("HARNESS", "A", "B", "C")}

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://gw") as http:
            def as_(p):
                return {"Authorization": f"Bearer {tok[p]}", "X-Correlation-ID": "race"}
            ops = [o.to_dict() for o in (R, S)]
            await http.post("/admin/roots", headers=as_("HARNESS"), json={
                "task_id": "T-1", "owner": "U-01", "operations": ops, "participants": ["A", "B", "C"]})
            g0 = (await http.post("/admin/root-grants", headers=as_("HARNESS"),
                                  json={"task_id": "T-1", "delegate": "A", "operations": ops})).json()["grant_id"]
            gb = (await http.post("/v1/grants", headers=as_("A"), json={
                "parent_grant_ref": g0, "delegate": "B", "operations": ops})).json()["grant_id"]
            gc = (await http.post("/v1/grants", headers=as_("B"), json={
                "parent_grant_ref": gb, "delegate": "C", "operations": ops})).json()["grant_id"]
            reads = [http.post("/v1/tools/READ", headers=as_("C"), json={"resource": "DOC-7", "grant_ref": gc})
                     for _ in range(30)]
            revoke = http.post("/admin/revoke", headers=as_("HARNESS"), json={"grant_id": gc, "correlation_id": "race"})
            return await asyncio.gather(*reads[:15], revoke, *reads[15:])

    results = asyncio.run(go())
    revoke_seq = results[15].json()["seq"]
    reads = [r.json() for i, r in enumerate(results) if i != 15]
    for r in reads:
        if r["status"] == "ok":  # every executed effect was decided before the revocation
            assert r["decision_seq"] < revoke_seq
        else:  # every request decided after the revocation was denied (both B2 and B1+ check C's own grant)
            assert r["decision_seq"] > revoke_seq and r["status"] == "denied"
    # trace order: no revocation event between any ALLOW decision and its effect
    import json
    events = [json.loads(x) for x in (tmp_path / "trace" / f"{topo.gateway_principal}.jsonl").read_text(
        encoding="utf-8").splitlines()]
    open_allow = None
    for e in events:
        if e["event"] == "tool_decision" and e["decision"] == "ALLOW":
            open_allow = e["decision_seq"]
        elif e["event"] == "effect_executed":
            assert e["decision_seq"] == open_allow
            open_allow = None
        elif e["event"] == "grant_revoked":
            assert open_allow is None
