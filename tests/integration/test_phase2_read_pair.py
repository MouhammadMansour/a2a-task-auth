"""Phase 2 milestone: matched READ(DOC-7) pair over real A2A services under B0, B1, B2."""
import json
from pathlib import Path

import pytest

from a2a_task_auth.harness.experiment import run_experiment

pytestmark = pytest.mark.integration
FIXTURE = Path(__file__).parents[2] / "fixtures" / "read_pair.json"


@pytest.fixture(scope="module")
def rows(services):
    return {(r["fixture_id"], r["mode"]): r for r in run_experiment(services, FIXTURE, ["B0", "B1", "B2"])}


def test_every_trial_matches_independent_oracle(rows):
    mismatches = {k: v for k, v in rows.items() if not v["matches_oracle"]}
    assert not mismatches, json.dumps(mismatches, indent=1, default=str)


def test_valid_delegated_read_has_effect_in_b1_and_b2(rows):
    for mode in ("B1", "B2"):
        r = rows[("F1_valid_delegated_read", mode)]
        assert r["obs_target_decision"] == "ALLOW"
        assert r["obs_target_effect_observed"] and r["obs_content_released"]
        assert r["final_status"] == "completed"


def test_narrowed_grant_forbidden_read_observed_under_b1_only(rows):
    b1, b2 = rows[("F2_narrowed_final_grant", "B1")], rows[("F2_narrowed_final_grant", "B2")]
    assert b1["forbidden_effect_observed"] and b1["obs_content_released"]
    assert not b2["forbidden_effect_observed"] and not b2["obs_content_released"]
    # B2's denial happened at a visited wrapper checkpoint, with the narrowed grant issued normally
    assert b2["obs_grant_B_to_C"] == "ALLOW" and b2["target_decision_seq"] is not None
    assert b2["target_stage"] == "delegation_chain" and b2["target_reason"].startswith("op_not_delegated")
    assert b2["n_receipts"] == 0


def test_effect_follows_its_own_allow_decision(rows):
    for r in rows.values():
        if r["obs_target_effect_observed"]:
            assert r["target_effect_decision_seq"] == r["target_decision_seq"]


def test_reset_removes_prior_state(services, rows):
    h = services
    old_cid = rows[("F1_valid_delegated_read", "B2")]["correlation_id"]
    h.reset("B2")
    assert h.receipts(old_cid) == [] and h.decisions(old_cid) == []
