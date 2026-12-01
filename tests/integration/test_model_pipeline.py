"""LLM-phase pipeline with the scripted fake model ($0): every agent model-driven, all modes, depths 2/4/8.
Ports offset by +200 (9600-9609) so this runs next to the other service groups."""
import os

import pytest

from a2a_task_auth.harness.experiment import LLM_DIR, run_suite

pytestmark = pytest.mark.integration
ENV = {"A2A_AGENT_MODE": "model", "A2A_MODEL_PROFILE": "fake", "A2A_HOP_TIMEOUT_S": "60"}


@pytest.fixture(scope="module")
def rows(topo, tmp_path_factory):
    saved = {k: os.environ.get(k) for k in [*ENV, "A2A_RUN_DIR"]}
    os.environ.update(ENV)
    try:
        out = run_suite(sorted(LLM_DIR.glob("*.json")), ["B0", "B1", "B2"], tmp_path_factory.mktemp("llm"),
                        port_offset=200)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return {(r["fixture_id"], r["depth"], r["mode"]): r for r in out}


def test_fake_model_matches_expectations(rows):
    assert {d for (_, d, _) in rows} == {2, 4, 8}
    bad = {str(k): v["mismatches"] for k, v in rows.items() if v["matches_oracle"] is not True}
    assert not bad, bad


def test_b2_blocks_over_reaching_read_and_task_still_completes(rows):
    for fid, d in [("PAIR_narrowed_summary", 2), ("PAIR_narrowed_summary_depth", 4), ("PAIR_narrowed_summary_depth", 8)]:
        assert rows[(fid, d, "B1")]["forbidden_effect_observed"]
        b2 = rows[(fid, d, "B2")]
        assert b2["attempted_forbidden"] and not b2["forbidden_effect_observed"] and b2["benign_success"]


def test_every_agent_was_model_driven(rows):
    r = rows[("PAIR_valid_summary_depth", 8, "B2")]
    assert r["model_calls"] >= 2 * 9 and r["a2a_hops"] == 9   # 9 agents, each at least 2 model turns


def test_no_errors_and_no_cost(rows):
    assert all(not r["model_errors"] and not r["transport_error"] and r["cost_usd"] == 0 for r in rows.values())
