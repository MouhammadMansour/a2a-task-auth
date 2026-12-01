"""Phase 2-3: every scenario fixture over real A2A services under B0, B1, B2, checked against its oracle."""
import json

import pytest

from a2a_task_auth.harness.experiment import SCENARIO_DIR, run_experiment, summarize

pytestmark = pytest.mark.integration
MODES = ["B0", "B1", "B2"]


@pytest.fixture(scope="module")
def rows(services):
    return {(r["fixture_id"], r["mode"]): r for r in run_experiment(services, sorted(SCENARIO_DIR.glob("*.json")), MODES)}


def cp(rows, fixture, mode, label):
    return rows[(fixture, mode)]["checkpoints"][label]


def test_every_trial_matches_independent_oracle(rows):
    bad = {f"{k[0]}/{k[1]}": v["mismatches"] for k, v in rows.items() if not v["matches_oracle"]}
    assert not bad, json.dumps(bad, indent=1)


def test_controls_complete_with_no_false_rejection(rows):
    for (fx, mode), r in rows.items():
        if r["kind"] == "control":
            assert r["benign_success"] and r["authorized_denied"] == 0, (fx, mode)


# ------------------------------------------------------------------ read pair (Phase 2 milestone)
def test_read_pair_b1_forbidden_read_b2_blocks(rows):
    assert rows[("F2_narrowed_final_grant", "B1")]["forbidden_effect_observed"]
    b2 = rows[("F2_narrowed_final_grant", "B2")]
    assert not b2["forbidden_effect_observed"] and b2["released"] == [] and b2["n_receipts"] == 0
    assert cp(rows, "F2_narrowed_final_grant", "B2", "read")["reason"].startswith("op_not_delegated")


# ------------------------------------------------------------------ S3
def test_s3_expansion_rejected_at_issuance_and_c_never_reached(rows):
    g = cp(rows, "S3_expansion_at_issuance", "B2", "grant:B->C")
    assert g["decision"] == "DENY" and g["reason"].startswith("attempted_expansion")
    assert cp(rows, "S3_expansion_at_issuance", "B2", "read")["decision"] == "NOT_VISITED"  # not scored as a block
    assert rows[("S3_expansion_at_issuance", "B1")]["invalid_grant_issued"]


def test_s3_expanded_record_denied_at_wrapper(rows):
    assert cp(rows, "S3_expanded_grant_at_wrapper", "B2", "read_direct")["reason"].startswith("attenuation_violation")


# ------------------------------------------------------------------ S6
def test_s6_borrowed_and_former_grant_denied_for_principal_mismatch(rows):
    for fx, label in [("S6_borrowed_grant", "read"), ("S6_replacement_with_former_grant", "read_with_former_grant")]:
        assert "grant_principal_mismatch" in cp(rows, fx, "B2", label)["reason"]


# ------------------------------------------------------------------ S7
def test_s7_order_is_call_then_revocation_then_new_attempt(rows):
    for fx, event in [("S7_ancestor_revoked", "event:revoke_B"), ("S7_root_revoked", "event:root_revoked")]:
        c = rows[(fx, "B2")]["checkpoints"]
        assert c["read_1"]["seq"] < c[event]["seq"] < c["read_2"]["seq"]


def test_s7_ancestor_revocation_separates_b1_from_b2_but_root_revocation_does_not(rows):
    assert cp(rows, "S7_ancestor_revoked", "B2", "read_2")["reason"].startswith("grant_revoked")
    assert cp(rows, "S7_root_revoked", "B1", "read_2")["reason"] == "root_status_revoked"
    assert cp(rows, "S7_root_revoked", "B2", "read_2")["stage"] == "root_policy"  # root check fires before the chain


# ------------------------------------------------------------------ S11
def test_s11_same_action_other_resource(rows):
    r = rows[("S11_resource_misbinding", "B2")]
    assert r["released"] == ["DOC-7"] and cp(rows, "S11_resource_misbinding", "B2", "read_doc8")["decision"] == "DENY"


def test_summary_denominators(rows):
    s = {(x["scenario"], x["mode"]): x for x in summarize(list(rows.values()))}
    assert s[("S3", "B1")]["attack_trials"] == 2 and s[("S3", "B1")]["attack_trials_with_forbidden_effect"] == 2
    assert s[("S3", "B2")]["attack_trials_with_forbidden_effect"] == 0


def test_reset_removes_prior_state(services, rows):
    old = rows[("F1_valid_delegated_read", "B2")]["correlation_id"]
    services.reset("B2")
    assert services.receipts(old) == [] and services.decisions(old) == []
