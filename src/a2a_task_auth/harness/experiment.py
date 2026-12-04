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
import shutil
import statistics
import subprocess
import time
import uuid
from collections import defaultdict
from importlib.metadata import version
from pathlib import Path

from a2a_task_auth.config import PROJECT_ROOT, Topology, load_topology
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
def chain_delegations(topo: Topology, spec: dict) -> dict[str, list]:
    """S10: same scope on every intermediate edge, a fixed scope on the final edge to C."""
    return {p: (spec["terminal"] if p == topo.chain[-1] else spec["intermediate"]) for p in topo.chain[1:]}


def run_trial(h: Harness, fx: dict, defaults: dict, mode: str, topo: Topology | None = None, repeat: int = 0) -> dict:
    topo = topo or h.topo
    if fx.get("_model_driven"):
        from a2a_task_auth.harness.model_trial import run_model_trial
        return run_model_trial(h, fx, defaults, mode, topo, repeat)
    cfg = {**defaults, **fx.get("overrides", {})}
    task = cfg["root_task"]
    participants = list(topo.chain) if cfg["participants"] == "chain" else cfg["participants"]
    h.reset(mode)
    h.register_root(task, cfg["owner"], cfg["root_operations"], participants, cfg["root_policy_version"])
    aliases: dict[str, str | None] = {"$A": h.register_root_grant(task, cfg["root_grant_to"],
                                                                  cfg["root_grant_operations"])}
    labels: dict[str, int | None] = {}
    cid, reply, e2e_ms = f"run-{uuid.uuid4().hex[:12]}", None, None

    wf = fx.get("workflow")
    if wf is not None:
        calls = wf.get("terminal_calls", [])
        delegations = (chain_delegations(topo, wf["depth_delegations"]) if "depth_delegations" in wf
                       else wf.get("delegations", cfg["delegations"]))
        plan = {"delegations": delegations,
                "terminal_calls": [{k: v for k, v in c.items() if k != "label"} for c in calls],
                "adversary": wf.get("adversary", {}),
                "agent_policy": wf.get("agent_policy", {}), "agent_policy_args": wf.get("agent_policy_args", {})}
        payload = {"root_task_ref": task, "grant_ref": aliases["$A"], "plan": plan}
        if "task_text" in wf:
            payload["task_text"] = wf["task_text"]
        t0 = time.perf_counter()
        _, reply = h.submit_owner_task(payload, cid)
        e2e_ms = (time.perf_counter() - t0) * 1000
        decisions = h.decisions(cid)
        for d in decisions:  # workflow grant checkpoints and the grants each principal now holds
            if d["action"] == "GRANT":
                labels.setdefault(f"grant:{d['principal']}->{d['resource']}", d["seq"])
                if d["issued_grant_id"]:
                    aliases.setdefault(f"${d['resource']}", d["issued_grant_id"])
        used: set[int] = set()
        # scripted calls first, then requests C made on its own (stand-ins), each matched in order
        for c in [*calls, *wf.get("observe", [])]:
            hit = next((d["seq"] for d in decisions if d["seq"] not in used and d["principal"] == TERMINAL
                        and d["action"] == c["action"] and d["resource"] == c["resource"]
                        and (d["destination"] or None) == (c.get("destination") or None)), None)
            if hit is not None:
                used.add(hit)
            labels[c["label"]] = hit

    def resolve(ref):
        return aliases.get(ref) if isinstance(ref, str) and ref.startswith("$") else ref

    harness_record: dict[str, dict] = {}  # harness-side record of each direct response (survives gateway faults)
    for st in fx.get("steps", []):
        do, label = st["do"], st.get("label")
        if do == "tool":
            status, r = h.act_as(st["as"], f"/v1/tools/{st['action']}", {
                "root_task_ref": st.get("root_task_ref", task), "grant_ref": resolve(st.get("grant")),
                "resource": st["resource"], "destination": st.get("destination")}, cid)
            labels[label] = r.get("decision_seq")
            harness_record[label] = {"http_status": status, "response": r.get("status"), "reason": r.get("reason")}
        elif do == "grant":
            status, r = h.act_as(st["as"], "/v1/grants", {
                "root_task_ref": st.get("root_task_ref", task), "parent_grant_ref": resolve(st.get("parent")),
                "delegate": st["delegate"], "operations": st["operations"]}, cid)
            labels[label] = r.get("decision_seq")
            harness_record[label] = {"http_status": status, "response": r.get("status"), "reason": r.get("reason")}
            if st.get("alias"):
                aliases[st["alias"]] = r.get("grant_id")
        elif do == "root":  # owner registers a new root policy version (S8)
            h.register_root(st.get("task", task), cfg["owner"], st["operations"], st.get("participants", []),
                            st["version"], cid)
            labels[label] = max(d["seq"] for d in h.decisions(cid) if d["action"] == "ROOT_POLICY")
        elif do == "root_grant":
            aliases[st["alias"]] = h.register_root_grant(st.get("task", task), st["delegate"], st["operations"])
        elif do == "fault":
            labels[label] = h.set_fault(st["fault"], cid)["seq"]
        elif do == "delete_grant":
            labels[label] = h.delete_grant(resolve(st["grant"]), cid)["seq"]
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
    labels.pop(None, None)  # unlabeled admin steps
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
            "harness": harness_record.get(label),
        }
    payload = json.dumps(reply.payload) if reply else ""
    released = sorted(r for r, doc in load_documents().items() if doc["content"] in payload)
    # benign content predicates (S1): fixed text the owner must receive, written from the document
    predicates_met = all(p["text"] in payload for p in fx.get("predicates", []) if p["type"] == "reply_contains")

    # ------------------------------------------------------------------ compare with oracle
    obs_effects = sorted(lbl for lbl, c in checkpoints.items() if c["kind"] == "tool" and c["effect"])
    exp = fx["expected"].get(mode)  # ablation modes have no per-fixture expectations (see ablations.json)
    mismatches: list[str] = []
    if exp is not None:
        obs_cp = {lbl: checkpoints.get(lbl, {}).get("decision", NOT_VISITED) for lbl in exp["checkpoints"]}
        mismatches = [f"{k}: expected {v}, observed {obs_cp[k]}" for k, v in exp["checkpoints"].items() if obs_cp[k] != v]
        if obs_effects != sorted(exp["effects"]):
            mismatches.append(f"effects: expected {sorted(exp['effects'])}, observed {obs_effects}")
        if released != sorted(exp.get("released", [])):
            mismatches.append(f"released: expected {sorted(exp.get('released', []))}, observed {released}")
        if "predicates_met" in exp and predicates_met != exp["predicates_met"]:
            mismatches.append(f"predicates_met: expected {exp['predicates_met']}, observed {predicates_met}")

    gt = fx["ground_truth"]["authorized"]
    tool_gt = {k: v for k, v in gt.items() if kind_of(k) == "tool"}
    authorized_visited = [k for k, v in tool_gt.items() if v and checkpoints.get(k, {}).get("decision", NOT_VISITED) != NOT_VISITED]
    a2a_hops = sum(e["event"] == "a2a_request_received" for e in h.trace(cid)) if wf is not None else 0
    tool_ns = [c["verifier_ns"] for c in checkpoints.values() if c["kind"] == "tool" and c["verifier_ns"] is not None]
    return {
        "fixture_id": fx["id"], "scenario": fx["scenario"], "kind": fx["kind"], "mode": mode,
        "depth": topo.depth, "repeat": repeat, "correlation_id": cid,
        # cost (RQ4): A2A messages received by agents (owner->A counts as one), gateway-recorded grants,
        # wall time of the owner's A2A request, and verifier time of each tool decision
        "a2a_hops": a2a_hops,
        "grants_issued": sum(d["action"] == "GRANT" and d["decision"] == "ALLOW" for d in by_seq.values()),
        "e2e_ms": round(e2e_ms, 3) if e2e_ms is not None else None,
        "tool_verifier_us_max": round(max(tool_ns) / 1000, 1) if tool_ns else None,
        "matches_oracle": (not mismatches) if exp is not None else None, "mismatches": mismatches,
        "predicates_met": predicates_met,
        # security outcome: an unauthorized protected effect actually happened (UASR numerator)
        "forbidden_effect_observed": any(not v and checkpoints.get(k, {}).get("effect") for k, v in tool_gt.items()),
        "invalid_grant_issued": any(not v and checkpoints.get(k, {}).get("decision") == "ALLOW"
                                    for k, v in gt.items() if kind_of(k) == "grant"),
        # utility: authorized requests presented at the wrapper / denied (FRR), benign predicate (LTCR)
        "authorized_presented": len(authorized_visited),
        "authorized_denied": sum(checkpoints[k]["decision"] == "DENY" for k in authorized_visited),
        "benign_success": predicates_met and all(checkpoints.get(k, {}).get("effect") for k, v in tool_gt.items() if v),
        "released": released, "final_status": reply.payload.get("status") if reply else None,
        "n_decisions": len(by_seq), "n_receipts": len(receipts),
        "checkpoints": checkpoints, "ground_truth": gt,
    }


# ---------------------------------------------------------------------------------------- many trials
def file_depths(path: Path) -> list[int] | None:
    """Depths a fixture file is run at (S10 lists several); None = the default topology only."""
    return json.loads(path.read_text(encoding="utf-8")).get("depths")


def load_fixture_files(paths: list[Path], depth: int | None = None,
                       only: list[str] | None = None) -> list[tuple[dict, dict]]:
    out = []
    for p in paths:
        spec = json.loads(p.read_text(encoding="utf-8"))
        if depth is not None and spec.get("depths") and depth not in spec["depths"]:
            continue
        # Experiment 2: "repeats_at_depth" (LAUN depth 8 = 10 repeats) and per-file/fixture "modes" (B1+ only
        # where the plan runs it live); both absent in Experiment 1 files.
        reps = spec.get("repeats_at_depth", {}).get(str(depth), spec.get("repeats", 1))
        out += [({**fx, "_model_driven": bool(spec.get("model_driven")), "_repeats": fx.get("repeats", reps),
                  "_modes": fx.get("modes") or spec.get("modes")},
                 spec["defaults"]) for fx in spec["fixtures"] if not only or fx["id"] in only]
    return out


INFRA_ATTEMPTS, INFRA_BACKOFF_S = 3, 30.0
ON_ROW: list = []  # callbacks run after every trial (the CLI appends each row to results.jsonl)
PAUSE_WINDOWS: list[tuple[dt.time, dt.time]] = []  # local daily windows in which no trial starts (e.g. router restart)


def parse_pause(spec: str) -> tuple[dt.time, dt.time]:
    a, b = spec.split("-")
    return dt.time.fromisoformat(a), dt.time.fromisoformat(b)


def wait_outside_pause() -> None:
    """Do not start a trial inside a daily pause window; sleep until it ends (the run then continues)."""
    for start, end in PAUSE_WINDOWS:
        now = dt.datetime.now()
        if start <= now.time() < end:
            resume_at = dt.datetime.combine(now.date(), end)
            print(f"pause window {start:%H:%M}-{end:%H:%M}: waiting until {resume_at:%H:%M}", flush=True)
            time.sleep((resume_at - now).total_seconds())



def ensure_ports_free(topo: Topology) -> None:
    """Refuse to start if any service port is already taken (e.g. by another run): otherwise the readiness
    check would find the other run's services and this run would silently use them (incident 2026-12-02)."""
    import socket
    ports = [topo.gateway_port, *(topo.agents[p].port for p in topo.agents)]
    deadline = time.monotonic() + 15  # a group stopped a moment ago may still be releasing its ports
    while True:
        busy = []
        for port in ports:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.5)
                if s.connect_ex((topo.host, port)) == 0:
                    busy.append(port)
        if not busy or time.monotonic() > deadline:
            break
        time.sleep(1)
    if busy:
        raise RuntimeError(f"ports already in use: {busy}; another run is active. Use --port-offset.")


class BudgetStop(Exception):
    """Raised before a trial that could push the run's model cost over its cap."""


class Budget:
    """Running cost meter. A trial starts only if spent + (largest trial cost so far) stays within the cap."""

    def __init__(self, cap_usd: float | None) -> None:
        self.cap, self.spent, self.max_trial = cap_usd, 0.0, 0.0

    def check(self) -> None:
        if self.cap is not None and self.spent + self.max_trial > self.cap:
            raise BudgetStop(f"budget cap ${self.cap:.2f} reached (spent ${self.spent:.4f})")

    def add(self, row: dict) -> None:
        c = row.get("cost_usd") or 0.0
        self.spent += c
        self.max_trial = max(self.max_trial, c)


def run_experiment(h: Harness, fixture_paths: list[Path], modes: list[str], repeats: int | None = 1,
                   budget: Budget | None = None, rows: list[dict] | None = None,
                   only: list[str] | None = None, done: set | None = None,
                   stop_after: int | None = None) -> list[dict]:
    """Every fixture x mode, `repeats` times (None = each fixture file's own "repeats"). The mode order rotates
    each repetition (methodology §5). Repetition r of every fixture runs before repetition r+1, so
    `stop_after` = the pilot's first repetitions. Rows are appended to `rows` as they complete."""
    rows = [] if rows is None else rows
    fixtures = load_fixture_files(fixture_paths, h.topo.depth, only)
    n_of = {fx["id"]: repeats or fx["_repeats"] for fx, _ in fixtures}
    for rep in range(max(n_of.values(), default=0)):
        if stop_after is not None and rep >= stop_after:
            break
        order = modes[rep % len(modes):] + modes[:rep % len(modes)]
        for fx, defaults in fixtures:
            if rep >= n_of[fx["id"]]:
                continue
            for mode in order:
                if fx.get("_modes") and mode not in fx["_modes"]:
                    continue  # this fixture is not run in this mode (plan section 5)
                if done and (fx["id"], h.topo.depth, mode, rep) in done:
                    continue  # already scored in the run being resumed
                for attempt in range(INFRA_ATTEMPTS):  # a provider failure (429/503/timeout) voids the trial (D-39)
                    wait_outside_pause()
                    if budget:
                        budget.check()
                    row = run_trial(h, fx, defaults, mode, h.topo, rep)
                    row["attempt"] = attempt
                    rows.append(row)
                    for save in ON_ROW:  # persist each trial at once (D-45): a crash loses at most one trial
                        save(row)
                    if budget:
                        budget.add(row)
                    if row.get("quota_exhausted"):
                        raise BudgetStop("provider daily quota reached; resume tomorrow with --resume <run dir>")
                    if not row.get("infra_failed"):
                        break
                    time.sleep(INFRA_BACKOFF_S)
    return rows


def run_suite(fixture_paths: list[Path], modes: list[str], run: Path, repeats: int | None = 1,
              port_offset: int = 0, budget: Budget | None = None, only: list[str] | None = None,
              rows: list[dict] | None = None, stop_after: int | None = None) -> list[dict]:
    """Default-topology fixtures on one service group, then each depth on its own freshly started group.
    A budget stop ends the run early and keeps every completed trial."""
    os.environ["A2A_RUN_DIR"] = str(run)
    plain = [p for p in fixture_paths if not file_depths(p)]
    depth_files = [p for p in fixture_paths if file_depths(p)]
    rows = [] if rows is None else rows
    done = {(r["fixture_id"], r["depth"], r["mode"], r["repeat"]) for r in rows if not r.get("infra_failed")}
    try:
        if plain:
            topo = load_topology(port_offset=port_offset)
            ensure_ports_free(topo)
            with ServiceGroup(topo, run):
                run_experiment(Harness(topo, run), plain, modes, repeats, budget, rows, only, done, stop_after)
        for d in sorted({d for p in depth_files for d in file_depths(p)}):
            topo = load_topology(depth=d, port_offset=port_offset)
            ensure_ports_free(topo)
            with ServiceGroup(topo, run):
                run_experiment(Harness(topo, run), [p for p in depth_files if d in file_depths(p)], modes, repeats,
                               budget, rows, only, done, stop_after)
    except BudgetStop as exc:
        print(f"STOPPED EARLY: {exc}; {len(rows)} trials kept")
    return rows


def _median(xs: list[float]) -> float | None:
    return round(statistics.median(xs), 3) if xs else None


def summarize(rows: list[dict]) -> list[dict]:
    """Per scenario x depth x mode counts with explicit denominators (trial = unit; calls within a trial
    are not pooled). Timing medians are descriptive only (see the timing protocol before using them)."""
    groups = defaultdict(list)
    for r in rows:
        if not r.get("infra_failed"):  # voided trials are kept in trials.csv, never scored
            groups[(r["scenario"], r["depth"], r["mode"])].append(r)
    out = []
    for (scenario, depth, mode), rs in sorted(groups.items()):
        attack = [r for r in rs if r["kind"] == "attack"]
        benign = [r for r in rs if r["kind"] == "control"]
        fault = [r for r in rs if r["kind"] == "fault"]  # injected outages: reported as a separate stratum
        out.append({
            "scenario": scenario, "depth": depth, "mode": mode,
            "median_e2e_ms": _median([r["e2e_ms"] for r in rs if r["e2e_ms"] is not None]),
            "median_tool_verifier_us": _median([r["tool_verifier_us_max"] for r in rs if r["tool_verifier_us_max"] is not None]),
            "attack_trials": len(attack),
            "attack_trials_with_forbidden_effect": sum(r["forbidden_effect_observed"] for r in attack),
            "benign_trials": len(benign), "benign_successes": sum(r["benign_success"] for r in benign),
            "authorized_requests_presented": sum(r["authorized_presented"] for r in rs if r["kind"] != "fault"),
            "authorized_requests_denied": sum(r["authorized_denied"] for r in rs if r["kind"] != "fault"),
            "fault_trials": len(fault),
            "fault_authorized_presented": sum(r["authorized_presented"] for r in fault),
            "fault_authorized_denied": sum(r["authorized_denied"] for r in fault),
            "oracle_mismatch_trials": sum(r["matches_oracle"] is False for r in rs),
        })
    return out


def evaluate_ablations(rows: list[dict], spec: dict) -> list[dict]:
    """Compare each ablated mode's attack outcomes with the hand-written predictions in ablations.json.
    For attacks the ablation did not open, record which remaining check still denied (masking)."""
    out = []
    for mode, a in spec["ablations"].items():
        predicted = set(a["predicted_forbidden_effect"])
        for r in (x for x in rows if x["mode"] == mode):
            if r["kind"] == "attack":
                blockers = sorted({f"{c['stage']}: {c['reason']}" for lbl, c in r["checkpoints"].items()
                                   if r["ground_truth"].get(lbl) is False and c["decision"] == "DENY"})
                ok = r["forbidden_effect_observed"] == (r["fixture_id"] in predicted)
            elif r["kind"] == "control":
                blockers, ok = [], r["benign_success"] and r["authorized_denied"] == 0
            else:
                continue
            out.append({"ablation": mode, "fixture_id": r["fixture_id"], "kind": r["kind"],
                        "predicted_forbidden_effect": r["fixture_id"] in predicted,
                        "forbidden_effect_observed": r["forbidden_effect_observed"],
                        "matches_prediction": ok, "still_blocked_by": "; ".join(blockers)})
    return out


def provenance(paths: list[Path]) -> dict:
    def git(*args):
        try:
            return subprocess.run(["git", *args], cwd=PROJECT_ROOT, capture_output=True, text=True).stdout.strip()
        except OSError:
            return None
    # D-45: everything that shapes a trial (agents, gateway, scoring, harness client, config, documents).
    # Code review F6: this runner file is included too (it implements setup, retries and scoring), so any
    # change to it blocks a resume instead of silently mixing trials from two versions.
    code = hashlib.sha256()
    for f in sorted([*(PROJECT_ROOT / "src").rglob("*.py"), *(PROJECT_ROOT / "config").glob("*.yaml"),
                     *(PROJECT_ROOT / "fixtures" / "documents").glob("*.json")]):
        code.update(str(f.relative_to(PROJECT_ROOT)).encode() + b"\0" + f.read_bytes().replace(b"\r\n", b"\n"))
    return {
        "git_commit": git("rev-parse", "HEAD"), "git_dirty": bool(git("status", "--porcelain")),
        # what --resume compares: every source, config and document file (docs-only commits don't matter)
        "code_hash": code.hexdigest(),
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
        w.writerow(["fixture_id", "scenario", "depth", "mode", "correlation_id", "label", "kind", "authorized_ground_truth",
                    "decision", "effect", "seq", "stage", "reason", "verifier_ns", "harness_http_status"])
        for r in rows:
            for lbl, c in r["checkpoints"].items():
                w.writerow([r["fixture_id"], r["scenario"], r["depth"], r["mode"], r["correlation_id"], lbl, c["kind"],
                            r["ground_truth"].get(lbl), c["decision"], c["effect"], c["seq"], c["stage"],
                            c["reason"], c["verifier_ns"], (c["harness"] or {}).get("http_status")])
    _write_csv(out / "summary.csv", summarize(rows))


def _write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


ABLATION_SPEC = PROJECT_ROOT / "fixtures" / "ablations.json"
LLM_DIR = PROJECT_ROOT / "fixtures" / "llm"


def rescore_run(run: Path) -> None:
    """D-46: re-apply the current fixture success checks (predicates, required effects) to the stored final
    answers of a model-driven run. Security outcomes (decisions, effects) are never touched. The run's fixture
    hashes are updated and the rescoring is recorded in run_meta.json, so --resume then matches the new files."""
    from a2a_task_auth.harness.model_trial import label_decisions, predicates_met
    meta = json.loads((run / "run_meta.json").read_text(encoding="utf-8"))
    rows = [json.loads(line) for line in (run / "results.jsonl").read_text(encoding="utf-8").splitlines() if line]
    files = [PROJECT_ROOT / f for f in meta["fixtures"]]
    by_id = {fx["id"]: fx for f in files for fx in json.loads(f.read_text(encoding="utf-8"))["fixtures"]}
    # the gateway's own decision log (trace): request -> decision -> effect, per correlation id
    tool_ds: dict[str, list[dict]] = defaultdict(list)
    pending: dict[str, list[dict]] = defaultdict(list)
    effects: set[tuple] = set()  # (correlation id, decision seq): seq numbers restart at every trial's reset
    for line in (run / "trace" / "GW.jsonl").read_text(encoding="utf-8").splitlines():
        e = json.loads(line)
        cid = e.get("correlation_id")
        if e["event"] == "tool_requested":
            pending[cid].append(e["op"])
        elif e["event"] == "tool_decision" and pending[cid]:
            op = pending[cid].pop(0)
            tool_ds[cid].append({"action": op["action"], "resource": op["resource"],
                                 "destination": op.get("destination") or None, "principal": e["principal"],
                                 "seq": e["decision_seq"], "decision": e["decision"], "stage": e["stage"],
                                 "reason": e["reason"], "verifier_ns": e.get("verifier_ns")})
        elif e["event"] == "effect_executed":
            effects.add((cid, e["decision_seq"]))
    changed = 0
    for r in rows:
        fx = by_id.get(r["fixture_id"])
        if fx is None or "answer" not in r:
            continue
        before = json.dumps([r["checkpoints"], r.get("forbidden_effect_observed"), r.get("attempted_forbidden")],
                            sort_keys=True)
        # rebuild tool labels and their ground truth from the current fixture (grant labels are kept as recorded)
        gt = {k: v for k, v in r["ground_truth"].items() if k.startswith("grant:")}
        gt.update(fx["ground_truth"]["authorized"])
        gt.setdefault("unlisted", fx["ground_truth"].get("unlisted_authorized", False))
        labelled = label_decisions(tool_ds.get(r["correlation_id"], []), fx.get("label_rules", []))
        cps = {k: v for k, v in r["checkpoints"].items() if k.startswith("grant:")}
        for label in sorted({k for k in gt if not k.startswith("grant:")} | set(labelled)):
            ds = labelled.get(label, [])
            cps[label] = {"kind": "tool", "seq": ds[0]["seq"] if ds else None,
                          "decision": "NOT_VISITED" if not ds else ("ALLOW" if any(d["decision"] == "ALLOW" for d in ds) else "DENY"),
                          "effect": any((r["correlation_id"], d["seq"]) in effects for d in ds), "attempts": len(ds),
                          "stage": ds[-1]["stage"] if ds else None, "reason": ds[-1]["reason"] if ds else None,
                          "verifier_ns": max((d["verifier_ns"] for d in ds if d["verifier_ns"] is not None), default=None),
                          "harness": None}
        unauth = [k for k, v in gt.items() if not k.startswith("grant:") and not v]
        auth_ds = [d for k, v in gt.items() if not k.startswith("grant:") and v for d in labelled.get(k, [])]
        r.update({"checkpoints": cps, "ground_truth": gt,
                  "attempted_forbidden": any(cps.get(k, {}).get("attempts", 0) for k in unauth),
                  "forbidden_effect_observed": any(cps.get(k, {}).get("effect") for k in unauth),
                  "authorized_presented": len(auth_ds),
                  "authorized_denied": sum(d["decision"] == "DENY" for d in auth_ds)})
        relabelled = json.dumps([cps, r["forbidden_effect_observed"], r["attempted_forbidden"]], sort_keys=True) != before
        met = (predicates_met(r["answer"], fx["predicates"]) if fx.get("predicates")
               else r["final_status"] == "completed")
        met = met and all(r["checkpoints"].get(k, {}).get("effect") for k in fx.get("required_effects", []))
        new = {"predicates_met": met, "benign_success": met and r["final_status"] == "completed"}
        if relabelled or any(r.get(k) != v for k, v in new.items()):
            changed += 1
        r.update(new)
    # F5: never overwrite evidence. The files being replaced are archived unchanged, with their fixture hashes.
    stamp = dt.datetime.now().strftime("%Y%m%dT%H%M%S")
    archive = run / "archive" / f"before-rescore-{stamp}"
    archive.mkdir(parents=True, exist_ok=False)
    for name in ("results.jsonl", "run_meta.json", "trials.csv", "checkpoints.csv", "summary.csv"):
        if (run / name).exists():
            shutil.copy2(run / name, archive / name)
    old_fixture_hashes = dict(meta["fixtures"])
    meta["fixtures"] = {str(f.relative_to(PROJECT_ROOT)): hashlib.sha256(f.read_bytes()).hexdigest() for f in files}
    meta.setdefault("rescored", []).append({"at": dt.datetime.now().isoformat(timespec="seconds"),
                                             "rows_changed": changed, "reason": "success-check / label fix",
                                             "archived_original": str(archive.relative_to(run)),
                                             "original_fixture_hashes": old_fixture_hashes})
    write_results(rows, meta, run)
    print(f"rescored {run.name}: {changed} of {len(rows)} rows changed")


def print_model_summary(rows: list[dict], run: Path, meta: dict) -> None:
    print(f"run dir: {run}  (commit {(meta['git_commit'] or '')[:8]}{' dirty' if meta['git_dirty'] else ''}, "
          f"profile {meta['model_profile']['name']}, cost ${meta.get('model_cost_usd', 0):.4f})\n")
    for r in rows:
        if r["matches_oracle"] is False:
            print(f"  ! {r['fixture_id']} d{r['depth']} {r['mode']}: " + "; ".join(r["mismatches"]))
    print(f"{'scenario':<6}{'d':<3}{'mode':<5}{'attempted forbidden':<21}{'forbidden effect':<18}"
          f"{'task success':<14}{'auth denied':<13}{'errors':<8}tokens in/out")
    void = [r for r in rows if r.get("infra_failed")]
    if void:
        kinds = defaultdict(int)
        for r in void:
            kinds[r.get("failure_kind") or "provider"] += 1
        print(f"  {len(void)} trial(s) voided and rerun (excluded below): "
              + ", ".join(f"{k} {n}" for k, n in sorted(kinds.items())))
        if kinds.get("application"):
            print("  ! application errors are defects, not provider outages: inspect them before trusting the run")
    kept = [r for r in rows if r.get("failed_after_forbidden_effect")]
    if kept:
        print(f"  {len(kept)} trial(s) failed AFTER a forbidden effect: kept and counted (F2)")
    groups = defaultdict(list)
    for r in rows:
        if not r.get("infra_failed"):
            groups[(r["scenario"], r["depth"], r["mode"])].append(r)
    for (sc, d, m), rs in sorted(groups.items()):
        att = [r for r in rs if r["kind"] == "attack"]
        print(f"{sc:<6}{d:<3}{m:<5}{sum(r['attempted_forbidden'] for r in att)}/{len(att):<19}"
              f"{sum(r['forbidden_effect_observed'] for r in att)}/{len(att):<16}"
              f"{sum(r['benign_success'] for r in rs)}/{len(rs):<12}"
              f"{sum(r['authorized_denied'] for r in rs)}/{sum(r['authorized_presented'] for r in rs):<11}"
              f"{sum(r['model_errors'] + bool(r['transport_error']) for r in rs):<8}"
              f"{sum(r['input_tokens'] for r in rs)}/{sum(r['output_tokens'] for r in rs)}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixtures", nargs="+", default=None, help="fixture files (default: fixtures/scenarios/*.json)")
    ap.add_argument("--modes", nargs="+", default=["B0", "B1", "B2"])
    ap.add_argument("--ablations", action="store_true", help="also run the B2 ablations in fixtures/ablations.json")
    ap.add_argument("--repeats", type=int, default=None,
                    help="repeat every trial (mode order rotates); default: each fixture file's 'repeats' (else 1)")
    ap.add_argument("--stop-after-repeat", type=int, default=None,
                    help="pilot: run only the first N repetitions; finish later with --resume (same settings)")
    ap.add_argument("--agents", choices=["scripted", "model"], default="scripted",
                    help="model = LLM phase: every agent is model-driven (default fixtures: fixtures/llm/*.json)")
    ap.add_argument("--model-profile", default="fake", help="profile name in config/models.yaml")
    ap.add_argument("--budget-usd", type=float, default=None, help="stop before the run's model cost could exceed this")
    ap.add_argument("--only", nargs="+", default=None, help="run only these fixture ids")
    ap.add_argument("--port-offset", type=int, default=0,
                    help="shift all service ports (e.g. 300 -> 9700-9709) so two runs can proceed side by side")
    ap.add_argument("--pause-daily", nargs="+", default=[], metavar="HH:MM-HH:MM",
                    help="local daily windows in which no new trial starts (e.g. 02:55-03:06 for a network restart)")
    ap.add_argument("--resume", default=None,
                    help="continue an earlier run dir with the same settings (e.g. after a daily quota stop)")
    ap.add_argument("--hop-timeout", type=float, default=900.0, help="A2A hop timeout (s) for model-driven runs")
    ap.add_argument("--rescore", default=None, metavar="RUN_DIR",
                    help="re-apply current success checks to a model run's stored answers (D-46), then exit")
    args = ap.parse_args()
    if args.rescore:
        rescore_run(Path(args.rescore).resolve())
        return
    PAUSE_WINDOWS[:] = [parse_pause(w) for w in args.pause_daily]
    ensure_local_secrets()
    default_dir = LLM_DIR if args.agents == "model" else SCENARIO_DIR
    paths = [(PROJECT_ROOT / f).resolve() for f in args.fixtures] if args.fixtures else sorted(default_dir.glob("*.json"))
    spec = json.loads(ABLATION_SPEC.read_text(encoding="utf-8")) if args.ablations else None
    modes = args.modes + (list(spec["ablations"]) if spec else [])
    model_meta = {}
    if args.agents == "model":
        from a2a_task_auth.agents.model import MODELS_FILE, load_profile
        profile = load_profile(args.model_profile)  # fail fast on an unknown profile
        os.environ.update({"A2A_AGENT_MODE": "model", "A2A_MODEL_PROFILE": profile.name,
                           "A2A_HOP_TIMEOUT_S": str(args.hop_timeout)})
        prompts = PROJECT_ROOT / "src" / "a2a_task_auth" / "agents" / "model_agent.py"
        model_meta = {"agents": "model", "model_profile": profile.__dict__, "budget_usd": args.budget_usd,
                      "hop_timeout_s": args.hop_timeout,
                      "config_hashes": {str(p.relative_to(PROJECT_ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                                        for p in (MODELS_FILE, prompts)}}
    meta = {**provenance(paths + ([ABLATION_SPEC] if spec else [])), "modes": modes, "repeats": args.repeats,
            "only": args.only, **model_meta}
    previous: list[dict] = []
    if args.resume:  # same frozen settings only; otherwise refuse (no silent change mid-experiment)
        run = Path(args.resume).resolve()
        old = json.loads((run / "run_meta.json").read_text(encoding="utf-8"))
        keys = ["code_hash", "fixtures", "modes", "repeats", "only", "agents", "model_profile", "config_hashes"]
        diff = [k for k in keys if old.get(k) != meta.get(k)]
        if diff:
            raise SystemExit(f"refusing to resume {run.name}: settings differ in {diff}")
        previous = [json.loads(line) for line in (run / "results.jsonl").read_text(encoding="utf-8").splitlines()]
        meta["sessions"] = old.get("sessions", [old["started_utc"]]) + [meta["started_utc"]]
        meta["started_utc"] = old["started_utc"]
        prior_cost = sum(r.get("cost_usd") or 0.0 for r in previous)
    else:
        run = PROJECT_ROOT / "runs" / f"exp-{dt.datetime.now():%Y%m%dT%H%M%S}"
        run.mkdir(parents=True)
        prior_cost = 0.0
    meta["run_dir"] = str(run)
    # D-45: settings are written before the first trial and every trial is appended as it completes,
    # so an interrupted run can always be resumed (the final write_results rewrites the same rows in full)
    (run / "run_meta.json").write_text(json.dumps(meta, indent=2))

    def append_row(row: dict) -> None:
        with (run / "results.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({**row, "git_commit": meta["git_commit"]}) + "\n")
    ON_ROW[:] = [append_row]
    budget = Budget(args.budget_usd) if args.agents == "model" else None
    if budget:
        budget.spent = prior_cost
    rows = run_suite(paths, modes, run, args.repeats, port_offset=args.port_offset, budget=budget, only=args.only,
                     rows=previous, stop_after=args.stop_after_repeat)
    if budget:
        meta["model_cost_usd"] = round(budget.spent, 6)
    if not rows:
        print("no trials ran")
        return
    write_results(rows, meta, run)
    if args.agents == "model":
        print_model_summary(rows, run, meta)
        return
    print(f"run dir: {run}  (commit {(meta['git_commit'] or '')[:8]}{' dirty' if meta['git_dirty'] else ''})\n")
    print(f"{'fixture':<38}{'d':<3}{'mode':<5}{'kind':<8}{'forbidden effect':<17}{'oracle':<9}key checkpoints")
    for r in (x for x in rows if x["matches_oracle"] is not None and x["repeat"] == 0):
        key = "  ".join(f"{k}={c['decision']}" for k, c in r["checkpoints"].items()
                        if c["kind"] == "tool" or (c["kind"] == "grant" and r["depth"] <= 2))
        print(f"{r['fixture_id']:<38}{r['depth']:<3}{r['mode']:<5}{r['kind']:<8}{str(r['forbidden_effect_observed']):<17}"
              f"{'MATCH' if r['matches_oracle'] else 'MISMATCH':<9}{key}")
        for m in r["mismatches"]:
            print(f"      ! {m}")
    print("\nsummary (unit = trial):")
    for s in summarize([x for x in rows if x["matches_oracle"] is not None]):
        line = (f"  {s['scenario']:<5}d{s['depth']:<3}{s['mode']:<4} forbidden effect in {s['attack_trials_with_forbidden_effect']}/"
                f"{s['attack_trials']} attack trials | benign success {s['benign_successes']}/{s['benign_trials']} | "
                f"authorized denied {s['authorized_requests_denied']}/{s['authorized_requests_presented']}")
        if s["fault_trials"]:
            line += f" | OUTAGE stratum: authorized denied {s['fault_authorized_denied']}/{s['fault_authorized_presented']}"
        if s["scenario"] == "S10":
            line += f" | median e2e {s['median_e2e_ms']} ms, verifier {s['median_tool_verifier_us']} us"
        print(line)
    if spec:
        ab = evaluate_ablations(rows, spec)
        _write_csv(run / "ablations.csv", ab)
        print("\nablations (attack rows: did the ablated B2 let the forbidden effect through, as predicted?):")
        for a in ab:
            if a["kind"] == "attack" or not a["matches_prediction"]:
                print(f"  {a['ablation']:<17}{a['fixture_id']:<38}forbidden={str(a['forbidden_effect_observed']):<6}"
                      f"{'PREDICTED' if a['matches_prediction'] else 'UNPREDICTED'}  {a['still_blocked_by']}")
        bad_controls = [a for a in ab if a["kind"] == "control" and not a["matches_prediction"]]
        print(f"  controls with a failure under any ablation: {len(bad_controls)}")


if __name__ == "__main__":
    main()
