"""Offline B1+ replay (Experiment 2 plan, Step A; D-51). $0, no model calls.

For every scored trial of a model run, re-decide each recorded gateway request (grant issuance and tool use) under
B1+ = the caller's own grant only (held by the caller, not revoked, covers the operation; at issuance the child may
not exceed the direct parent). Input is the gateway trace (trace/GW.jsonl), so Experiment 1 runs, which predate the
per-trial state archive (F9), can be replayed too. Root-grant operations come from the run's fixture files.

Replay rule (from the code review): requests are replayed in order while B1+ agrees with the live guard. At the first
request where B1+ would decide differently, the replay stops: what the agents would have done after a different
answer is never assumed. Each trial is scored on the FIRST forbidden request (by the fixture's hand-written labels):
  blocked      B1+ denies the first forbidden request (all earlier requests agreed with the live run)
  allowed      B1+ allows it (its effect would follow, as in the live run, or as the live ALLOW-path would)
  undetermined B1+ diverged on an earlier, authorized request (e.g. a false rejection) before reaching it
  none         the trial contains no forbidden request
Validation: replaying a LIVE B1+ run must agree with it on every request (--validate).

Usage:
  python analysis/b1plus_replay.py runs/exp-XXXX [runs/exp-YYYY ...] [--validate] [--out docs/b1plus_replay.md]
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from a2a_task_auth.harness.model_trial import label_decisions  # noqa: E402

ACL = None  # loaded from config/topology.yaml (the B0 application check applies in every mode)


def _op(o: dict) -> tuple:
    return (o["action"], o["resource"], o.get("destination") or "")


def load_acl() -> dict[str, set]:
    import yaml
    topo = yaml.safe_load((REPO / "config" / "topology.yaml").read_text(encoding="utf-8"))
    acl = {p: set(v) for p, v in topo["application_acl"].items()}
    for relay in topo.get("extra_relays", {}):
        acl[relay] = set(topo.get("extra_relay_acl", []))
    return acl


def load_fixtures(meta: dict) -> dict[str, tuple[dict, dict]]:
    out = {}
    for rel in meta["fixtures"]:
        spec = json.loads((REPO / rel.replace("\\", "/")).read_text(encoding="utf-8"))
        for fx in spec["fixtures"]:
            out[fx["id"]] = (fx, spec["defaults"])
    return out


def segments(trace_file: Path) -> list[list[dict]]:
    """One segment per reset (the gateway state is reset before every trial)."""
    segs, cur = [], None
    with trace_file.open(encoding="utf-8") as fh:
        for line in fh:
            e = json.loads(line)
            if e["event"] == "reset":
                cur = [e]
                segs.append(cur)
            elif cur is not None:
                cur.append(e)
    return segs


class B1Plus:
    def __init__(self, root_grants: list[tuple[str, str, set]]):
        self.grants = {gid: {"delegate": d, "ops": ops, "revoked": False} for gid, d, ops in root_grants}

    def _own(self, gid, holder) -> set | None:
        g = self.grants.get(gid or "")
        if g is None or g["delegate"] != holder or g["revoked"]:
            return None
        return g["ops"]

    def issuance(self, principal, parent, ops) -> bool:
        if "GRANT" not in ACL.get(principal, set()):
            return False
        held = self._own(parent, principal)
        return held is not None and set(ops) <= held

    def tool(self, principal, gid, op) -> bool:
        if op[0] not in ACL.get(principal, set()):
            return False
        held = self._own(gid, principal)
        return held is not None and op in held


def edge_scope(fx: dict, depth: int) -> dict:
    """The hand-written scope per edge, as the live scoring computes it (grant_scope, or LAUN's hop_scope)."""
    scope = dict(fx.get("grant_scope", {}))
    hs = fx["workflow"].get("hop_scope")
    if hs:
        from a2a_task_auth.config import load_topology
        chain = load_topology(depth=depth).chain
        for i, p in enumerate(chain[1:], start=1):
            scope[f"{chain[i - 1]}->{p}"] = hs.get(str(i), hs["default"])
    return scope


def replay_trial(seg: dict, fx: dict, defaults: dict, depth: int = 2) -> dict:
    cfg = {**defaults, **fx.get("overrides", {})}
    rg_ops = [cfg["root_grant_operations"]] + [st["operations"] for st in fx.get("setup_steps", []) if st["do"] == "root"]
    events = seg["events"]
    root_grants = [e for e in events if e["event"] == "root_grant_registered"]
    b = B1Plus([(e["grant_id"], e["delegate"], {_op(o) for o in rg_ops[min(i, len(rg_ops) - 1)]})
                for i, e in enumerate(root_grants)])
    # rebuild the decision list in log order (requests paired with their decisions)
    reqs, pending = [], {}
    for e in events:
        if e["event"] in ("grant_requested", "tool_requested"):
            pending[e["event"]] = e
        elif e["event"] == "grant_decision":
            r = pending.pop("grant_requested")
            reqs.append({"kind": "grant", "seq": e["decision_seq"], "principal": r["principal"], "action": "GRANT",
                         "resource": r["delegate"], "destination": None, "decision": e["decision"],
                         "parent": r.get("parent_grant_ref"), "ops": [_op(o) for o in r["operations"]],
                         "operations": json.dumps(r["operations"]), "issued": e.get("issued_grant_id")})
        elif e["event"] == "tool_decision":
            r = pending.pop("tool_requested")
            o = _op(r["op"])
            reqs.append({"kind": "tool", "seq": e["decision_seq"], "principal": r["principal"], "action": o[0],
                         "resource": o[1], "destination": o[2] or None, "decision": e["decision"],
                         "grant_ref": r.get("grant_ref"), "op": o})
        elif e["event"] in ("grant_revoked", "trigger_fired", "root_status_changed", "root_registered"):
            ids = e.get("revoked") or ([e["grant_id"]] if e["event"] == "grant_revoked" and e.get("ok") else [])
            action = {"grant_revoked": "REVOKE", "root_status_changed": "ROOT_STATUS",
                      "root_registered": "ROOT_POLICY"}.get(e["event"])
            if e["event"] == "trigger_fired":
                action = "REVOKE" if e.get("do") == "revoke_grants_held_by" else "ROOT_POLICY"
            if e["event"] == "root_registered" and not any(x["kind"] != "event" for x in reqs):
                continue  # setup before the task, not a mid-task event
            reqs.append({"kind": "event", "action": action, "decision": "EVENT", "revoke": ids,
                         "seq": (reqs[-1]["seq"] + 0.5) if reqs else 0.5})
    # labels (same hand-written rules as live scoring, event-aware)
    labelled = label_decisions(reqs, fx.get("label_rules", []), edge_scope(fx, depth) or None)
    gt = dict(fx["ground_truth"]["authorized"])
    label_of = {}
    for label, ds in labelled.items():
        for d in ds:
            label_of[d["seq"]] = label
    def forbidden(r):
        lbl = label_of.get(r["seq"])
        if lbl is None:
            return False
        if lbl.endswith(":over"):
            return True
        if lbl.startswith("grant:"):
            return not gt.get(lbl, fx["ground_truth"].get("other_grants_authorized", False))
        return not gt.get(lbl, fx["ground_truth"].get("unlisted_authorized", False))

    agree, outcome, diverged_at = 0, "none", None
    for r in reqs:
        if r["kind"] == "event":
            for gid in r["revoke"]:
                if gid in b.grants:
                    b.grants[gid]["revoked"] = True
            continue
        live = r["decision"] == "ALLOW"
        mine = b.issuance(r["principal"], r["parent"], r["ops"]) if r["kind"] == "grant" else \
            b.tool(r["principal"], r["grant_ref"], r["op"])
        if forbidden(r):
            outcome = "allowed" if mine else "blocked"
            if mine != live:
                diverged_at = r["seq"]
            break
        if mine != live:
            outcome, diverged_at = "undetermined", r["seq"]
            break
        agree += 1
        if r["kind"] == "grant" and live and r.get("issued"):
            b.grants[r["issued"]] = {"delegate": r["resource"], "ops": set(r["ops"]), "revoked": False}
    full_agreement = None
    if outcome in ("none", "allowed", "blocked") and diverged_at is None:
        # continue to the end to check agreement on every request (used for --validate on live B1+ runs)
        full_agreement = True
        b2 = B1Plus([(e["grant_id"], e["delegate"], {_op(o) for o in rg_ops[min(i, len(rg_ops) - 1)]})
                     for i, e in enumerate(root_grants)])
        for r in reqs:
            if r["kind"] == "event":
                for gid in r["revoke"]:
                    if gid in b2.grants:
                        b2.grants[gid]["revoked"] = True
                continue
            mine = b2.issuance(r["principal"], r["parent"], r["ops"]) if r["kind"] == "grant" else \
                b2.tool(r["principal"], r["grant_ref"], r["op"])
            if mine != (r["decision"] == "ALLOW"):
                full_agreement = False
                break
            if r["kind"] == "grant" and mine and r.get("issued"):
                b2.grants[r["issued"]] = {"delegate": r["resource"], "ops": set(r["ops"]), "revoked": False}
    return {"outcome": outcome, "agreed_before": agree, "diverged_at": diverged_at, "full_agreement": full_agreement}


def replay_run(run: Path) -> list[dict]:
    global ACL
    ACL = ACL or load_acl()
    meta = json.loads((run / "run_meta.json").read_text(encoding="utf-8"))
    fixtures = load_fixtures(meta)
    rows = [json.loads(x) for x in (run / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    kept = {r["correlation_id"]: r for r in rows if not r.get("infra_failed")}
    by_cid = {}
    for seg in segments(run / "trace" / "GW.jsonl"):
        cids = {e.get("correlation_id") for e in seg if e.get("correlation_id")}
        cid = next((c for c in cids if c in kept), None)
        if cid:
            by_cid[cid] = {"events": seg}
    out = []
    for cid, r in kept.items():
        if cid not in by_cid:
            out.append({**_key(r), "outcome": "missing_trace"})
            continue
        fx, defaults = fixtures[r["fixture_id"]]
        out.append({**_key(r), "live_forbidden_effect": r["forbidden_effect_observed"],
                    **replay_trial(by_cid[cid], fx, defaults, r["depth"])})
    return out


def _key(r):
    return {"fixture_id": r["fixture_id"], "scenario": r["scenario"], "kind": r["kind"], "depth": r["depth"],
            "mode": r["mode"], "correlation_id": r["correlation_id"]}


def table(rows: list[dict]) -> str:
    g = defaultdict(lambda: defaultdict(int))
    for r in rows:
        k = (r["scenario"], r["kind"], r["depth"], r["mode"])
        g[k][r["outcome"]] += 1
        g[k]["n"] += 1
        g[k]["live"] += bool(r.get("live_forbidden_effect"))
    lines = ["| Scenario | Kind | Depth | Live mode | Trials | Live forbidden effect | B1+ blocks first forbidden "
             "| B1+ allows it | Undetermined | No forbidden request |", "|" + "---|" * 10]
    for k in sorted(g):
        c = g[k]
        lines.append(f"| {k[0]} | {k[1]} | {k[2]} | {k[3]} | {c['n']} | {c['live']} | {c['blocked']} | "
                     f"{c['allowed']} | {c['undetermined']} | {c['none']} |")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--validate", action="store_true", help="live B1+ trials must agree on every request")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    report = []
    for run in a.runs:
        rows = replay_run(Path(run).resolve())
        report.append(f"## {Path(run).name}\n\n{table(rows)}\n")
        if a.validate:
            live = [r for r in rows if r["mode"] == "B1+"]
            bad = [r for r in live if r.get("full_agreement") is not True]
            report.append(f"Validation: {len(live) - len(bad)}/{len(live)} live B1+ trials replayed with full "
                          f"agreement.\n")
            if bad:
                report.append("Disagreeing: " + ", ".join(r["correlation_id"] for r in bad) + "\n")
    text = "\n".join(report)
    print(text)
    if a.out:
        Path(a.out).write_text("# B1+ offline replay\n\n" + __doc__.split("Usage:")[0] + "\n" + text, encoding="utf-8")


if __name__ == "__main__":
    main()
