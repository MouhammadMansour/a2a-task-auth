"""S10: the same valid / invalid READ at depths 1, 2, 4, 8, each depth on its own freshly started service group
(ports offset by +100 so it can run next to the session's depth-2 services)."""
import os

import pytest

from a2a_task_auth.harness.experiment import SCENARIO_DIR, run_suite

pytestmark = pytest.mark.integration
DEPTHS = [1, 2, 4, 8]


@pytest.fixture(scope="module")
def rows(topo, tmp_path_factory):
    saved = os.environ.get("A2A_RUN_DIR")
    try:
        out = run_suite([SCENARIO_DIR / "s10_depth.json"], ["B0", "B1", "B2"], tmp_path_factory.mktemp("depth"),
                        port_offset=100 + int(os.environ.get("A2A_PORT_OFFSET", 0)))
    finally:
        if saved is not None:
            os.environ["A2A_RUN_DIR"] = saved
    return {(r["fixture_id"], r["depth"], r["mode"]): r for r in out}


def test_all_depths_match_oracle(rows):
    assert {d for (_, d, _) in rows} == set(DEPTHS)
    bad = {str(k): v["mismatches"] for k, v in rows.items() if not v["matches_oracle"]}
    assert not bad, bad


def test_hops_and_grants_grow_with_depth(rows):
    for d in DEPTHS:
        r = rows[("S10_valid_path", d, "B2")]
        assert r["grants_issued"] == d          # one recorded delegation per edge
        assert r["a2a_hops"] == d + 1           # owner -> A, then one A2A message per edge


def test_b2_blocks_narrowed_final_edge_at_every_depth(rows):
    for d in DEPTHS:
        assert rows[("S10_narrowed_final_edge", d, "B1")]["forbidden_effect_observed"]
        r = rows[("S10_narrowed_final_edge", d, "B2")]
        assert not r["forbidden_effect_observed"]
        assert r["checkpoints"]["read"]["reason"].startswith("op_not_delegated")
