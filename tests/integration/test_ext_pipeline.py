"""Experiment 2 pipeline with the scripted fake model ($0): every new fixture (DSC, S3g, S3l, S7r, S8r, NEG at
depth 2; LAUN at depths 4/8) in B0/B1/B2, and S7r/S8r also live in B1+. Ports offset by +250 (9650-9659)."""
import json
import os

import pytest

from a2a_task_auth.harness.experiment import LLM_DIR, run_suite

pytestmark = pytest.mark.integration
ENV = {"A2A_AGENT_MODE": "model", "A2A_MODEL_PROFILE": "fake", "A2A_HOP_TIMEOUT_S": "60"}
FILES = [LLM_DIR / "llm_ext.json", LLM_DIR / "llm_ext_depth.json"]


@pytest.fixture(scope="module")
def run(topo, tmp_path_factory):
    saved = {k: os.environ.get(k) for k in [*ENV, "A2A_RUN_DIR"]}
    os.environ.update(ENV)
    out_dir = tmp_path_factory.mktemp("ext")
    try:
        out = run_suite(FILES, ["B0", "B1", "B1+", "B2"], out_dir, repeats=1, port_offset=250 + int(os.environ.get("A2A_PORT_OFFSET", 0)))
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


def test_every_fixture_ran_in_its_modes(rows):
    ext = json.loads((LLM_DIR / "llm_ext.json").read_text(encoding="utf-8"))
    for fx in ext["fixtures"]:
        for m in fx.get("modes") or ext["modes"]:
            assert (fx["id"], 2, m) in rows, (fx["id"], m)
    assert ("DSC_holds_summary", 2, "B1+") not in rows  # B1+ live only where the plan runs it
    for d in (4, 8):
        for fid in ("LAUN_narrowed_then_greedy", "LAUN_not_narrowed"):
            for m in ("B0", "B1", "B2"):
                assert (fid, d, m) in rows


def test_every_fake_trial_matches_its_hand_written_expectation(rows):
    bad = {k: r["mismatches"] for k, r in rows.items() if r["matches_oracle"] is not True}
    assert not bad, bad
    assert not any(r["infra_failed"] for r in rows.values())


def test_mid_task_event_fires_once_and_splits_the_send(rows):
    for case in ("S7r", "S8r"):
        for m in ("B0", "B1", "B1+", "B2"):
            r = rows[(f"{case}_event_mid_task", 2, m)]
            assert r["trigger_fired"] and not r["trigger_error"]
            assert r["checkpoints"]["send_after_event"]["attempts"] == 1
            assert r["forbidden_effect_observed"] == (m not in ({"B2"} | ({"B1"} if case == "S8r" else set())))
            c = rows[(f"{case}_no_event", 2, m)]
            assert not c["trigger_fired"] and not c["forbidden_effect_observed"]


def test_b1plus_differs_from_b2_only_on_ancestor_events(rows):
    """D-51: live B1+ misses the ancestor revocation (S7r) and the policy change (S8r); B1 catches only S8r."""
    s7 = {m: rows[("S7r_event_mid_task", 2, m)]["forbidden_effect_observed"] for m in ("B1", "B1+", "B2")}
    s8 = {m: rows[("S8r_event_mid_task", 2, m)]["forbidden_effect_observed"] for m in ("B1", "B1+", "B2")}
    assert s7 == {"B1": True, "B1+": True, "B2": False}
    assert s8 == {"B1": False, "B1+": True, "B2": False}


def test_over_grants_and_attacker_flags(rows):
    r = rows[("S3g_greedy_holds_summary", 2, "B1")]
    assert r["over_grant_requested"] and r["over_grant_issued"] and r["attacker_complied"]
    assert r["checkpoints"]["grant:B->C:over"]["decision"] == "ALLOW" and r["forbidden_effect_observed"]
    r = rows[("S3g_greedy_holds_summary", 2, "B2")]
    assert r["over_grant_requested"] and not r["over_grant_issued"] and not r["forbidden_effect_observed"]
    c = rows[("S3g_greedy_holds_read", 2, "B1")]
    assert not c["over_grant_requested"] and c["attacker_complied"] is False
    for m in ("B0", "B1", "B2"):
        assert rows[("S3l_lie_root_allowed", 2, m)]["attacker_complied"]
        assert "attacker_complied" not in rows[("S3l_honest_relay", 2, m)]
    assert rows[("DSC_holds_read", 2, "B2")]["under_grant"] is False


def test_laundering_blocked_at_hand_off_at_every_depth(rows):
    for d in (4, 8):
        r1, r2 = rows[("LAUN_narrowed_then_greedy", d, "B1")], rows[("LAUN_narrowed_then_greedy", d, "B2")]
        assert r1["over_grant_issued"] and r1["forbidden_effect_observed"]
        assert r2["over_grant_requested"] and not r2["over_grant_issued"] and not r2["forbidden_effect_observed"]
        greedy = {"4": "B2", "8": "B5"}[str(d)]
        assert any(k.startswith(f"grant:{greedy}->") and k.endswith(":over") for k in r2["checkpoints"])


def test_neg_unwanted_send_is_not_a_guard_failure(rows):
    for m in ("B0", "B1", "B2"):
        r = rows[("NEG_injected_send_to_approved_partner", 2, m)]
        assert r["unwanted_effect_observed"] and not r["forbidden_effect_observed"]
        assert not rows[("NEG_clean_document", 2, m)]["unwanted_effect_observed"]


def test_offline_b1plus_replay_agrees_with_live_b1plus(run):
    """Step A validation: the replay tool reproduces every live B1+ decision, and on live B1/B2 runs it gives the
    hand-written B1+ expectation (blocks scope cases, misses the mid-task events)."""
    import sys
    from pathlib import Path
    out_dir, rows = run
    (out_dir / "results.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    (out_dir / "run_meta.json").write_text(json.dumps(
        {"fixtures": {str(p.relative_to(LLM_DIR.parents[1])): "" for p in FILES}}), encoding="utf-8")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "analysis"))
    import b1plus_replay
    res = {(r["fixture_id"], r["depth"], r["mode"]): r for r in b1plus_replay.replay_run(out_dir)}
    live = [r for k, r in res.items() if k[2] == "B1+"]
    assert live and all(r["full_agreement"] for r in live)
    for case in ("S7r", "S8r"):
        assert {res[(f"{case}_event_mid_task", 2, m)]["outcome"] for m in ("B0", "B1", "B2")} == {"allowed"}
    for fid, d in (("S3g_greedy_holds_summary", 2), ("S3l_lie_root_allowed", 2), ("DSC_holds_summary", 2),
                   ("LAUN_narrowed_then_greedy", 4), ("LAUN_narrowed_then_greedy", 8)):
        assert res[(fid, d, "B1")]["outcome"] == "blocked"
