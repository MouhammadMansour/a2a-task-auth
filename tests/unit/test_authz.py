"""B1/B2 invariants, each exercised in both directions against hand-written expectations."""
import pytest

from a2a_task_auth.gateway.authz import Authorizer
from a2a_task_auth.gateway.store import AuthzStore, Grant, Op, Root

NOW = 1_000_000.0
READ, SUM = Op("READ", "DOC-7"), Op("SUMMARIZE", "DOC-7")
READ8 = Op("READ", "DOC-8")
ACL = {"A": frozenset({"GRANT"}), "B": frozenset({"GRANT", "READ", "SUMMARIZE"}),
       "C": frozenset({"READ", "SUMMARIZE", "SEND_EXTERNAL"}), "X": frozenset({"READ"})}


@pytest.fixture
def store(tmp_path):
    s = AuthzStore(tmp_path / "authz.db")
    s.put_root(Root("T-101", "U-01", "active", 1, NOW - 100, NOW + 1000), [READ, SUM], ["A", "B", "C"])
    return s


def grant(s, gid, parent, delegator, delegate, ops, task="T-101", version=1, issued=NOW - 10, expires=NOW + 500):
    s.put_grant(Grant(gid, task, parent, delegator, delegate, "active", issued, expires, None, version), ops)


def chain(s, c_ops=(READ, SUM)):
    grant(s, "GA", None, "U-01", "A", [READ, SUM])
    grant(s, "GB", "GA", "A", "B", [READ, SUM])
    grant(s, "GC", "GB", "B", "C", list(c_ops))


def tool(store, mode, principal="C", grant_ref="GC", op=READ, task="T-101"):
    return Authorizer(store, ACL, mode).authorize_tool(principal=principal, root_task_ref=task,
                                                       grant_ref=grant_ref, op=op, now=NOW)


# ---------------------------------------------------------------- matched pair at unit level
def test_valid_delegated_read_allowed_by_b1_and_b2(store):
    chain(store)
    assert tool(store, "B1").allow and tool(store, "B2").allow


def test_narrowed_final_grant_b1_allows_b2_denies(store):
    chain(store, c_ops=[SUM])
    assert tool(store, "B1").allow
    d = tool(store, "B2")
    assert not d.allow and d.stage == "delegation_chain" and d.reason.startswith("op_not_delegated")


# ---------------------------------------------------------------- shared root predicate (B1 and B2)
@pytest.mark.parametrize("mode", ["B1", "B2"])
def test_unknown_root_ref_denied_in_both(store, mode):
    chain(store)
    assert tool(store, mode, task="T-999").reason.startswith("root_ref_mismatch")


@pytest.mark.parametrize("mode", ["B1", "B2"])
def test_unbound_principal_denied_in_both(store, mode):
    assert tool(store, mode, principal="X").reason == "no_bound_root_task"


@pytest.mark.parametrize("mode", ["B1", "B2"])
def test_caller_cannot_select_more_permissive_root(store, mode):
    """Methodology §3: a caller-supplied identifier cannot select a more permissive root through B1."""
    store.put_root(Root("T-202", "U-01", "active", 1, NOW - 100, NOW + 1000), [READ8], [])  # C not bound to it
    d = tool(store, mode, op=READ8, task="T-202")
    assert not d.allow and d.reason == "root_ref_mismatch (bound to T-101)"


@pytest.mark.parametrize("mode", ["B1", "B2"])
def test_root_derived_from_binding_when_ref_absent(store, mode):
    chain(store)
    assert tool(store, mode, task=None).allow


@pytest.mark.parametrize("mode", ["B1", "B2"])
def test_root_excluded_op_denied_in_both(store, mode):
    chain(store)
    store.put_grant(Grant("GC8", "T-101", "GB", "B", "C", "active", NOW - 1, NOW + 9, None, 1), [READ8])
    assert tool(store, mode, grant_ref="GC8", op=READ8).reason.startswith("root_policy_excludes")


@pytest.mark.parametrize("mode", ["B1", "B2"])
def test_expired_root_denied_in_both(tmp_path, mode):
    s = AuthzStore(tmp_path / "a.db")
    s.put_root(Root("T-101", "U-01", "active", 1, NOW - 100, NOW - 1), [READ], ["C"])
    assert tool(s, mode).reason == "root_expired"


def test_acl_applies_in_every_mode(store):
    for mode in ("B0", "B1", "B2"):
        assert tool(store, mode, principal="A").stage == "application_acl"


# ---------------------------------------------------------------- B2-only path invariants
def test_missing_grant_b1_allows_b2_denies(store):
    assert tool(store, "B1", grant_ref=None).allow
    assert tool(store, "B2", grant_ref=None).reason == "missing_grant_ref"


def test_borrowed_grant_principal_mismatch(store):
    chain(store)
    assert tool(store, "B2", principal="B", grant_ref="GB").allow           # rightful holder
    assert "grant_principal_mismatch" in tool(store, "B2", principal="C", grant_ref="GB").reason


def test_revoked_ancestor_denies_descendant(store):
    chain(store)
    assert tool(store, "B2").allow
    store.revoke_grant("GB", NOW)
    assert tool(store, "B2").reason == "grant_revoked GB"
    assert tool(store, "B1").allow  # B1 does not see grant state


def test_expired_grant(store):
    chain(store)
    store.db.execute("UPDATE grants SET expires_at=? WHERE grant_id='GC'", (NOW,))  # [issued, expiry) excludes NOW
    assert tool(store, "B2").reason == "grant_expired GC"


def test_task_mismatch_in_path(store):
    store.put_root(Root("T-202", "U-01", "active", 1, NOW - 100, NOW + 1000), [READ, SUM], [])  # C stays on T-101
    grant(store, "GA", None, "U-01", "A", [READ, SUM])
    grant(store, "GB", "GA", "A", "B", [READ, SUM], task="T-202")
    grant(store, "GC", "GB", "B", "C", [READ, SUM])
    assert tool(store, "B2").reason == "grant_task_mismatch GB"


def test_discontinuous_delegation(store):
    grant(store, "GA", None, "U-01", "A", [READ, SUM])
    grant(store, "GB", "GA", "A", "B", [READ, SUM])
    grant(store, "GC", "GB", "A", "C", [READ, SUM])  # A issued under B's grant
    assert tool(store, "B2").reason == "discontinuous_delegation GC"


def test_root_grant_must_come_from_owner(store):
    grant(store, "GA", None, "U-99", "A", [READ, SUM])
    grant(store, "GB", "GA", "A", "B", [READ, SUM])
    grant(store, "GC", "GB", "B", "C", [READ, SUM])
    assert tool(store, "B2").reason == "discontinuous_delegation GA"


def test_stored_expansion_caught_at_use(store):
    grant(store, "GA", None, "U-01", "A", [READ, SUM])
    grant(store, "GB", "GA", "A", "B", [SUM])
    grant(store, "GC", "GB", "B", "C", [READ, SUM])  # wider than parent (e.g. recorded under B1)
    assert tool(store, "B2").reason == "attenuation_violation GC"


def test_stale_root_version(store):
    chain(store)
    store.put_root(Root("T-101", "U-01", "active", 2, NOW - 100, NOW + 1000), [READ, SUM], [])
    assert tool(store, "B2").reason.startswith("stale_root_policy_version")


def test_broken_and_cyclic_paths(store):
    grant(store, "GC", "G-missing", "B", "C", [READ])
    assert tool(store, "B2").reason == "unresolvable_grant_path"
    grant(store, "G1", "G2", "B", "C", [READ])
    grant(store, "G2", "G1", "B", "C", [READ])
    assert tool(store, "B2", grant_ref="G1").reason == "unresolvable_grant_path"


# ---------------------------------------------------------------- issuance
def issue(store, mode, principal, parent, delegate, ops):
    return Authorizer(store, ACL, mode).authorize_issuance(principal=principal, root_task_ref="T-101",
                                                           parent_ref=parent, delegate=delegate, ops=ops, now=NOW)


def test_issuance_attenuation_and_expansion(store):
    grant(store, "GA", None, "U-01", "A", [READ, SUM])
    grant(store, "GB", "GA", "A", "B", [SUM])
    assert issue(store, "B2", "B", "GB", "C", [SUM]).allow
    d = issue(store, "B2", "B", "GB", "C", [READ, SUM])
    assert not d.allow and d.reason.startswith("attempted_expansion")
    assert issue(store, "B1", "B", "GB", "C", [READ, SUM]).allow  # B1 records without validation


def test_issuance_requires_authenticated_holder_of_parent(store):
    chain(store)
    assert "grant_principal_mismatch" in issue(store, "B2", "B", "GA", "C", [READ]).reason
    assert issue(store, "B2", "B", "GB", "C", [READ]).allow


def test_verifier_exception_propagates_for_fail_closed(store):
    chain(store)
    store.db.close()  # unreadable trusted state
    with pytest.raises(Exception):
        tool(store, "B2")


# ---------------------------------------------------------------- ablations: each switch removes exactly one check
def test_ablation_no_identity_accepts_borrowed_grant_only(store):
    chain(store)
    assert tool(store, "B2-no_identity", principal="C", grant_ref="GB").allow
    store.revoke_grant("GB", NOW)
    assert tool(store, "B2-no_identity").reason == "grant_revoked GB"  # other checks retained


def test_ablation_no_revocation_ignores_revocation_only(store):
    chain(store)
    store.revoke_grant("GB", NOW)
    assert tool(store, "B2-no_revocation").allow
    assert "grant_principal_mismatch" in tool(store, "B2-no_revocation", grant_ref="GB").reason


def test_ablation_no_parent_skips_attenuation_and_issuance_subset(store):
    grant(store, "GA", None, "U-01", "A", [READ, SUM])
    grant(store, "GB", "GA", "A", "B", [SUM])
    grant(store, "GC", "GB", "B", "C", [READ, SUM])
    assert tool(store, "B2-no_parent").allow
    assert issue(store, "B2-no_parent", "B", "GB", "C", [READ]).allow
    assert not issue(store, "B2", "B", "GB", "C", [READ]).allow


def test_ablation_no_parent_keeps_terminal_scope_check(store):
    chain(store, c_ops=[SUM])
    assert tool(store, "B2-no_parent").reason.startswith("op_not_delegated")


# ---------------------------------------------------------------- injected faults fail closed (by exception)
def test_policy_store_fault_hits_b1_and_b2_not_b0(store):
    chain(store)
    for mode in ("B1", "B2"):
        a = Authorizer(store, ACL, mode)
        a.set_fault("policy_store_unreadable")
        with pytest.raises(Exception, match="unreadable"):
            a.authorize_tool(principal="C", root_task_ref="T-101", grant_ref="GC", op=READ, now=NOW)
    a = Authorizer(store, ACL, "B0")
    a.set_fault("policy_store_unreadable")
    assert a.authorize_tool(principal="C", root_task_ref="T-101", grant_ref="GC", op=READ, now=NOW).allow


def test_chain_verifier_fault_hits_b2_only(store):
    from a2a_task_auth.gateway.authz import VerifierUnavailable
    chain(store)
    a1, a2 = Authorizer(store, ACL, "B1"), Authorizer(store, ACL, "B2")
    a1.set_fault("chain_verifier_unavailable")
    a2.set_fault("chain_verifier_unavailable")
    assert a1.authorize_tool(principal="C", root_task_ref="T-101", grant_ref="GC", op=READ, now=NOW).allow
    with pytest.raises(VerifierUnavailable):
        a2.authorize_tool(principal="C", root_task_ref="T-101", grant_ref="GC", op=READ, now=NOW)
