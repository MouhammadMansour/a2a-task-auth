"""LLM-phase pipeline with the scripted fake model ($0): every agent model-driven, all modes, depths 2/4/8.
Ports offset by +200 (9600-9609) so this runs next to the other service groups."""
import os

import pytest

import json

from a2a_task_auth.harness.experiment import LLM_DIR, provenance, rescore_run, run_suite, write_results

pytestmark = pytest.mark.integration
ENV = {"A2A_AGENT_MODE": "model", "A2A_MODEL_PROFILE": "fake", "A2A_HOP_TIMEOUT_S": "60"}
FILES = sorted(p for p in LLM_DIR.glob("*.json") if not p.stem.startswith("llm_ext"))  # Experiment 1 only


@pytest.fixture(scope="module")
def run(topo, tmp_path_factory):
    saved = {k: os.environ.get(k) for k in [*ENV, "A2A_RUN_DIR"]}
    os.environ.update(ENV)
    out_dir = tmp_path_factory.mktemp("llm")
    try:
        out = run_suite(FILES, ["B0", "B1", "B2"], out_dir, port_offset=200 + int(os.environ.get("A2A_PORT_OFFSET", 0)))
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return out_dir, out


@pytest.fixture(scope="module")
def rows(run):
    return {(r["fixture_id"], r["depth"], r["mode"]): r for r in run[1]}


def test_every_trial_archived_its_state(run):
    """F9: decisions, receipts and the full grant/policy state are saved per trial (replayable offline)."""
    out_dir, out = run
    snaps = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (out_dir / "state").glob("*.json")}
    assert {r["correlation_id"] for r in out} <= set(snaps)
    s = snaps[out[0]["correlation_id"]]
    assert s["state"]["roots"] and s["state"]["grants"] and s["decisions"]


def test_rescore_archives_originals_and_is_stable(run):
    """F5: rescoring keeps the original files; with unchanged fixtures no row changes."""
    out_dir, out = run
    write_results(out, {**provenance(FILES), "model_profile": {"name": "fake"}}, out_dir)
    before = (out_dir / "results.jsonl").read_text(encoding="utf-8")
    rescore_run(out_dir)
    archived = list((out_dir / "archive").glob("before-rescore-*/results.jsonl"))
    assert len(archived) == 1 and archived[0].read_text(encoding="utf-8") == before
    meta = json.loads((out_dir / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["rescored"][-1]["rows_changed"] == 0 and meta["rescored"][-1]["original_fixture_hashes"]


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
