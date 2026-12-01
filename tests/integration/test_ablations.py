"""B2 ablations over real services: each disabled component re-opens exactly the predicted attacks."""
import json

import pytest

from a2a_task_auth.harness.experiment import ABLATION_SPEC, SCENARIO_DIR, evaluate_ablations, run_experiment

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def ablation_rows(services):
    spec = json.loads(ABLATION_SPEC.read_text(encoding="utf-8"))
    rows = run_experiment(services, sorted(SCENARIO_DIR.glob("*.json")), list(spec["ablations"]))
    return evaluate_ablations(rows, spec)


def test_every_ablation_outcome_matches_prediction(ablation_rows):
    bad = [a for a in ablation_rows if not a["matches_prediction"]]
    assert not bad, json.dumps(bad, indent=1)


def test_predicted_masking_is_observed(ablation_rows):
    by = {(a["ablation"], a["fixture_id"]): a for a in ablation_rows}
    assert "op_not_delegated" in by[("B2-no_parent", "F2_narrowed_final_grant")]["still_blocked_by"]
    assert "grant_task_mismatch" in by[("B2-no_identity", "S5_unrelated_grant")]["still_blocked_by"]
    assert "root_status_revoked" in by[("B2-no_revocation", "S7_root_revoked")]["still_blocked_by"]
