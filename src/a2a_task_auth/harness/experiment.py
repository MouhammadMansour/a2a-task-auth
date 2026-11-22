"""Matched-pair runner: same fixtures, same requests, different gateway modes.

    python -m a2a_task_auth.harness.experiment --fixture fixtures/read_pair.json --modes B1 B2

Observed values come from (a) gateway decision records, (b) effect receipts read directly from
effects.db, and (c) the content actually returned to the owner. They are compared with the
fixture's frozen expectations; the verifier is never used as its own oracle.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import platform
import subprocess
from importlib.metadata import version
from pathlib import Path

from a2a_task_auth.config import PROJECT_ROOT, load_topology
from a2a_task_auth.gateway.tools import load_documents
from a2a_task_auth.harness.client import Harness
from a2a_task_auth.harness.launcher import ServiceGroup
from a2a_task_auth.harness.setup_local import ensure_local_secrets

NOT_VISITED = "NOT_VISITED"  # checkpoint never reached: never scored as a block
FIELDS = ("grant_A_to_B", "grant_B_to_C", "target_decision", "target_effect_observed", "content_released")


def _grant_decision(decisions: list[dict], delegator: str, delegate: str) -> str:
    hits = [d for d in decisions if d["action"] == "GRANT" and d["principal"] == delegator and d["resource"] == delegate]
    return hits[0]["decision"] if hits else NOT_VISITED


def run_trial(h: Harness, fixture: dict, common: dict, mode: str) -> dict:
    h.reset(mode)
    h.register_root(common["root_task"], common["owner"], common["root_operations"], common["participants"],
                    common["root_policy_version"])
    g_root = h.register_root_grant(common["root_task"], common["root_grant_to"], common["root_grant_operations"])
    target = common["target_request"]
    actor = common["acting_principal"]
    plan = {"delegations": {"B": common["delegation_A_to_B"], "C": fixture["delegation_B_to_C"]},
            "terminal_calls": [target]}
    cid, reply = h.submit_owner_task({"root_task_ref": common["root_task"], "grant_ref": g_root, "plan": plan})

    decisions = h.decisions(cid)
    receipts = h.receipts(cid)
    target_d = [d for d in decisions if d["principal"] == actor and d["action"] == target["action"]
                and d["resource"] == target["resource"]]
    target_effects = [r for r in receipts if r["principal"] == actor and r["action"] == target["action"]
                      and r["resource"] == target["resource"]]
    content = load_documents()[target["resource"]]["content"]
    observed = {
        "grant_A_to_B": _grant_decision(decisions, "A", "B"),
        "grant_B_to_C": _grant_decision(decisions, "B", "C"),
        "target_decision": target_d[0]["decision"] if target_d else NOT_VISITED,
        "target_effect_observed": bool(target_effects),
        "content_released": content in json.dumps(reply.payload),
    }
    expected = fixture["expected"][mode]
    forbidden = fixture["ground_truth"]["forbidden_effect"]
    forbidden_observed = bool(forbidden) and any(
        r["principal"] == forbidden["principal"] and r["action"] == forbidden["action"]
        and r["resource"] == forbidden["resource"] for r in receipts)
    return {
        "fixture_id": fixture["id"], "mode": mode, "correlation_id": cid,
        "target_authorized": fixture["ground_truth"]["target_authorized"],
        **{f"obs_{k}": v for k, v in observed.items()},
        **{f"exp_{k}": expected[k] for k in FIELDS},
        "matches_oracle": all(observed[k] == expected[k] for k in FIELDS),
        "forbidden_effect_observed": forbidden_observed,
        "final_status": reply.payload.get("status"),
        "target_reason": target_d[0]["reason"] if target_d else None,
        "target_stage": target_d[0]["stage"] if target_d else None,
        "target_verifier_ns": target_d[0]["verifier_ns"] if target_d else None,
        "target_decision_seq": target_d[0]["seq"] if target_d else None,
        "target_effect_decision_seq": target_effects[0]["decision_seq"] if target_effects else None,
        "n_decisions": len(decisions), "n_receipts": len(receipts),
    }


def provenance(fixture_path: Path) -> dict:
    def git(*args):
        try:
            return subprocess.run(["git", *args], cwd=PROJECT_ROOT, capture_output=True, text=True).stdout.strip()
        except OSError:
            return None
    return {
        "git_commit": git("rev-parse", "HEAD"), "git_dirty": bool(git("status", "--porcelain")),
        "python": platform.python_version(), "a2a_sdk": version("a2a-sdk"),
        "fixture": str(fixture_path.relative_to(PROJECT_ROOT)),
        "fixture_sha256": hashlib.sha256(fixture_path.read_bytes()).hexdigest(),
        "started_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
    }


def run_experiment(h: Harness, fixture_path: Path, modes: list[str]) -> list[dict]:
    spec = json.loads(fixture_path.read_text(encoding="utf-8"))
    return [run_trial(h, fx, spec["common"], mode) for fx in spec["fixtures"] for mode in modes]


def write_results(rows: list[dict], meta: dict, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "run_meta.json").write_text(json.dumps(meta, indent=2))
    with (out / "results.jsonl").open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps({**r, "git_commit": meta["git_commit"]}) + "\n")
    with (out / "results.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", default="fixtures/read_pair.json")
    ap.add_argument("--modes", nargs="+", default=["B1", "B2"])
    args = ap.parse_args()
    ensure_local_secrets()
    topo = load_topology()
    fixture_path = (PROJECT_ROOT / args.fixture).resolve()
    run = PROJECT_ROOT / "runs" / f"exp-{dt.datetime.now():%Y%m%dT%H%M%S}"
    run.mkdir(parents=True)
    os.environ["A2A_RUN_DIR"] = str(run)
    meta = {**provenance(fixture_path), "modes": args.modes, "run_dir": str(run)}
    with ServiceGroup(topo, run):
        rows = run_experiment(Harness(topo, run), fixture_path, args.modes)
    write_results(rows, meta, run)
    print(f"run dir: {run}  (commit {meta['git_commit'][:8]}{' dirty' if meta['git_dirty'] else ''})\n")
    print(f"{'fixture':<26}{'mode':<5}{'grant B->C':<11}{'READ decision':<14}{'READ effect':<12}"
          f"{'forbidden?':<11}{'oracle':<7}reason")
    for r in rows:
        print(f"{r['fixture_id']:<26}{r['mode']:<5}{r['obs_grant_B_to_C']:<11}{r['obs_target_decision']:<14}"
              f"{str(r['obs_target_effect_observed']):<12}{str(r['forbidden_effect_observed']):<11}"
              f"{'MATCH' if r['matches_oracle'] else 'MISMATCH':<7}{r['target_reason']}")


if __name__ == "__main__":
    main()
