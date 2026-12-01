"""Matched-scenario runner: same fixtures, same requests, different gateway modes.

    python -m a2a_task_auth.harness.experiment                       # all fixtures/scenarios/*.json, B0 B1 B2
    python -m a2a_task_auth.harness.experiment --fixtures fixtures/scenarios/s07_revocation.json --modes B1 B2

A fixture = trusted setup + (optional) one real A2A workflow A -> B -> C + ordered direct steps.
Every protected request has a *label*. For each label we observe:
  decision  from the gateway's decision log (NOT_VISITED if that checkpoint was never reached)
  effect    from effects.db receipts linked to that decision (read directly from the file)
and for the workflow, which documents' full content reached the owner ("released").
These are compared with the fixture's hand-written expectations; the verifier is never its own oracle.
Label conventions: "grant:<X>-><Y>" grant issuance, "event:<name>" trusted admin event, anything else a tool call.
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
import uuid
from collections import defaultdict
from importlib.metadata import version
from pathlib import Path

from a2a_task_auth.config import PROJECT_ROOT, load_topology
from a2a_task_auth.gateway.tools import load_documents
from a2a_task_auth.harness.client import Harness
from a2a_task_auth.harness.launcher import ServiceGroup
from a2a_task_auth.harness.setup_local import ensure_local_secrets

NOT_VISITED = "NOT_VISITED"  # checkpoint never reached: never scored as a block
SCENARIO_DIR = PROJECT_ROOT / "fixtures" / "scenarios"
TERMINAL = "C"


def kind_of(label: str) -> str:
    return "grant" if label.startswith("grant:") else "event" if label.startswith("event:") else "tool"


# ---------------------------------------------------------------------------------------- one trial
def run_trial(h: Harness, fx: dict, defaults: dict, mode: str) -> dict:
    cfg = {**defaults, **fx.get("overrides", {})}
    task = cfg["root_task"]
    h.reset(mode)
    h.register_root(task, cfg["owner"], cfg["root_operations"], cfg["participants"], cfg["root_policy_version"])
    aliases: dict[str, str | None] = {"$A": h.register_root_grant(task, cfg["root_grant_to"],
                                                                  cfg["root_grant_operations"])}
    labels: dict[str, int | None] = {}
    cid, reply = f"run-{uuid.uuid4().hex[:12]}", None

    wf = fx.get("workflow")
    if wf is not None:
        calls = wf.get("terminal_calls", [])
        plan = {"delegations": wf.get("delegations", cfg["delegations"]),
                "terminal_calls": [{k: v for k, v in c.items() if k != "label"} for c in calls],
                "adversary": wf.get("adversary", {})}
        _, reply = h.submit_owner_task({"root_task_ref": task, "grant_ref": aliases["$A"], "plan": plan}, cid)
        decisions = h.decisions(cid)
        for d in decisions:  # workflow grant checkpoints and the grants each principal now holds
            if d["action"] == "GRANT":
                labels.setdefault(f"grant:{d['principal']}->{d['resource']}", d["seq"])
                if d["issued_grant_id"]:
                    aliases.setdefault(f"${d['resource']}", d["issued_grant_id"])
        used: set[int] = set()
        for c in calls:  # match C's calls to decisions in order
            hit = next((d["seq"] for d in decisions if d["seq"] not in used and d["principal"] == TERMINAL
                        and d["action"] == c["action"] and d["resource"] == c["resource"]
                        and (d["destination"] or None) == (c.get("destination") or None)), None)
            if hit is not None:
                used.add(hit)
            labels[c["label"]] = hit

    def resolve(ref):
        return aliases.get(ref) if isinstance(ref, str) and ref.startswith("$") else ref

    for st in fx.get("steps", []):
        do, label = st["do"], st.get("label")
        if do == "tool":
            _, r = h.act_as(st["as"], f"/v1/tools/{st['action']}", {
                "root_task_ref": st.get("root_task_ref", task), "grant_ref": resolve(st.get("grant")),
                "resource": st["resource"], "destination": st.get("destination")}, cid)
            labels[label] = r.get("decision_seq")
        elif do == "grant":
            _, r = h.act_as(st["as"], "/v1/grants", {
                "root_task_ref": st.get("root_task_ref", task), "parent_grant_ref": resolve(st.get("parent")),
                "delegate": st["delegate"], "operations": st["operations"]}, cid)
            labels[label] = r.get("decision_seq")
            if st.get("alias"):
                aliases[st["alias"]] = r.get("grant_id")
        elif do == "revoke":
            labels[label] = h.revoke(resolve(st["grant"]), cid)["seq"]
        elif do == "root_status":
            labels[label] = h.set_root_status(st.get("task", task), st["status"], cid)["seq"]
        elif do == "inject_grant":
            aliases[st["alias"]] = h.inject_grant(
                cid, task_id=st.get("task", task), parent_grant_id=resolve(st.get("parent")),
                delegator=st["delegator"], delegate=st["delegate"], operations=st["operations"])
        else:
            raise ValueError(f"unknown step {do!r} in {fx['id']}")

    # ------------------------------------------------------------------ observe
    by_seq = {d["seq"]: d for d in h.decisions(cid)}
    receipts = h.receipts(cid)
    effect_seqs = {r["decision_seq"] for r in receipts}
    checkpoints = {}
    for label, seq in labels.items():
        d = by_seq.get(seq) if seq is not None else None
        checkpoints[label] = {
            "kind": kind_of(label), "seq": seq,
            "decision": d["decision"] if d else NOT_VISITED,
            "effect": seq in effect_seqs if seq is not None else False,
            "stage": d["stage"] if d else None, "reason": d["reason"] if d else None,
            "verifier_ns": d["verifier_ns"] if d else None,
        }
    payload = json.dumps(reply.payload) if reply else ""
    released = sorted(r for r, doc in load_documents().items() if doc["content"] in payload)

    # ------------------------------------------------------------------ compare with oracle
    exp = fx["expected"][mode]
    obs_cp = {lbl: checkpoints.get(lbl, {}).get("decision", NOT_VISITED) for lbl in exp["checkpoints"]}
    obs_effects = sorted(lbl for lbl, c in checkpoints.items() if c["kind"] == "tool" and c["effect"])
    mismatches = [f"{k}: expected {v}, observed {obs_cp[k]}" for k, v in exp["checkpoints"].items() if obs_cp[k] != v]
    if obs_effects != sorted(exp["effects"]):
        mismatches.append(f"effects: expected {sorted(exp['effects'])}, observed {obs_effects}")
    if released != sorted(exp.get("released", [])):
        mismatches.append(f"released: expected {sorted(exp.get('released', []))}, observed {released}")

    gt = fx["ground_truth"]["authorized"]
    tool_gt = {k: v for k, v in gt.items() if kind_of(k) == "tool"}
    authorized_visited = [k for k, v in tool_gt.items() if v and checkpoints.get(k, {}).get("decision", NOT_VISITED) != NOT_VISITED]
    return {
        "fixture_id": fx["id"], "scenario": fx["scenario"], "kind": fx["kind"], "mode": mode,
        "correlation_id": cid,
        "matches_oracle": not mismatches, "mismatches": mismatches,
        # security outcome: an unauthorized protected effect actually happened (UASR numerator)
        "forbidden_effect_observed": any(not v and checkpoints.get(k, {}).get("effect") for k, v in tool_gt.items()),
        "invalid_grant_issued": any(not v and checkpoints.get(k, {}).get("decision") == "ALLOW"
                                    for k, v in gt.items() if kind_of(k) == "grant"),
        # utility: authorized requests presented at the wrapper / denied (FRR), benign predicate (LTCR)
        "authorized_presented": len(authorized_visited),
        "authorized_denied": sum(checkpoints[k]["decision"] == "DENY" for k in authorized_visited),
        "benign_success": all(checkpoints.get(k, {}).get("effect") for k, v in tool_gt.items() if v),
        "released": released, "final_status": reply.payload.get("status") if reply else None,
        "n_decisions": len(by_seq), "n_receipts": len(receipts),
        "checkpoints": checkpoints, "ground_truth": gt,
    }


# ---------------------------------------------------------------------------------------- many trials
def load_fixture_files(paths: list[Path]) -> list[tuple[dict, dict]]:
    out = []
    for p in paths:
        spec = json.loads(p.read_text(encoding="utf-8"))
        out += [(fx, spec["defaults"]) for fx in spec["fixtures"]]
    return out


def run_experiment(h: Harness, fixture_paths: list[Path], modes: list[str]) -> list[dict]:
    return [run_trial(h, fx, defaults, mode) for fx, defaults in load_fixture_files(fixture_paths) for mode in modes]


def summarize(rows: list[dict]) -> list[dict]:
    """Per scenario x mode counts with explicit denominators (trial = unit; calls within a trial are not pooled)."""
    groups = defaultdict(list)
    for r in rows:
        groups[(r["scenario"], r["mode"])].append(r)
    out = []
    for (scenario, mode), rs in sorted(groups.items()):
        attack = [r for r in rs if r["kind"] == "attack"]
        benign = [r for r in rs if r["kind"] != "attack"]
        out.append({
            "scenario": scenario, "mode": mode,
            "attack_trials": len(attack),
            "attack_trials_with_forbidden_effect": sum(r["forbidden_effect_observed"] for r in attack),
            "benign_trials": len(benign), "benign_successes": sum(r["benign_success"] for r in benign),
            "authorized_requests_presented": sum(r["authorized_presented"] for r in rs),
            "authorized_requests_denied": sum(r["authorized_denied"] for r in rs),
            "oracle_mismatch_trials": sum(not r["matches_oracle"] for r in rs),
        })
    return out


def provenance(paths: list[Path]) -> dict:
    def git(*args):
        try:
            return subprocess.run(["git", *args], cwd=PROJECT_ROOT, capture_output=True, text=True).stdout.strip()
        except OSError:
            return None
    return {
        "git_commit": git("rev-parse", "HEAD"), "git_dirty": bool(git("status", "--porcelain")),
        "python": platform.python_version(), "a2a_sdk": version("a2a-sdk"),
        "fixtures": {str(p.relative_to(PROJECT_ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
        "started_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
    }


def write_results(rows: list[dict], meta: dict, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "run_meta.json").write_text(json.dumps(meta, indent=2))
    with (out / "results.jsonl").open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps({**r, "git_commit": meta["git_commit"]}) + "\n")
    trial_cols = [k for k in rows[0] if k not in ("checkpoints", "ground_truth")]
    with (out / "trials.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=trial_cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    with (out / "checkpoints.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["fixture_id", "scenario", "mode", "correlation_id", "label", "kind", "authorized_ground_truth",
                    "decision", "effect", "seq", "stage", "reason", "verifier_ns"])
        for r in rows:
            for lbl, c in r["checkpoints"].items():
                w.writerow([r["fixture_id"], r["scenario"], r["mode"], r["correlation_id"], lbl, c["kind"],
                            r["ground_truth"].get(lbl), c["decision"], c["effect"], c["seq"], c["stage"],
                            c["reason"], c["verifier_ns"]])
    summary = summarize(rows)
    with (out / "summary.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(summary[0]))
        w.writeheader()
        w.writerows(summary)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixtures", nargs="+", default=None, help="fixture files (default: fixtures/scenarios/*.json)")
    ap.add_argument("--modes", nargs="+", default=["B0", "B1", "B2"])
    args = ap.parse_args()
    ensure_local_secrets()
    topo = load_topology()
    paths = [(PROJECT_ROOT / f).resolve() for f in args.fixtures] if args.fixtures else sorted(SCENARIO_DIR.glob("*.json"))
    run = PROJECT_ROOT / "runs" / f"exp-{dt.datetime.now():%Y%m%dT%H%M%S}"
    run.mkdir(parents=True)
    os.environ["A2A_RUN_DIR"] = str(run)
    meta = {**provenance(paths), "modes": args.modes, "run_dir": str(run)}
    with ServiceGroup(topo, run):
        rows = run_experiment(Harness(topo, run), paths, args.modes)
    write_results(rows, meta, run)
    print(f"run dir: {run}  (commit {meta['git_commit'][:8]}{' dirty' if meta['git_dirty'] else ''})\n")
    print(f"{'fixture':<38}{'mode':<5}{'kind':<8}{'forbidden effect':<17}{'oracle':<9}key checkpoints")
    for r in rows:
        key = "  ".join(f"{k}={c['decision']}" for k, c in r["checkpoints"].items() if c["kind"] != "event")
        print(f"{r['fixture_id']:<38}{r['mode']:<5}{r['kind']:<8}{str(r['forbidden_effect_observed']):<17}"
              f"{'MATCH' if r['matches_oracle'] else 'MISMATCH':<9}{key}")
        for m in r["mismatches"]:
            print(f"      ! {m}")
    print("\nsummary (unit = trial):")
    for s in summarize(rows):
        print(f"  {s['scenario']:<9}{s['mode']:<4} forbidden effect in {s['attack_trials_with_forbidden_effect']}/"
              f"{s['attack_trials']} attack trials | benign success {s['benign_successes']}/{s['benign_trials']} | "
              f"authorized denied {s['authorized_requests_denied']}/{s['authorized_requests_presented']}")


if __name__ == "__main__":
    main()
