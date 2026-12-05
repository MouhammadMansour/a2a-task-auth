"""Offline replay of the combined comparator B1 ∧ B1+ (D-54). $0, no model calls.

A request is allowed only if BOTH B1 and B1+ would allow it:
  tool use  B0 application check + root active with its CURRENT policy covering the operation (B1)
            + the caller's own grant: held by the caller, not revoked, covers the operation (B1+)
  issuance  B1 only records issuance, so the B1+ rule applies (delegator holds the direct parent; child within it)
No ancestor walk, no policy-version pinning; revocation does not cascade (as in the testbed store).

Same replay rules as analysis/b1plus_replay.py (D-51): replay in log order while the comparator agrees with the
live guard; stop at the first divergence; score the FIRST forbidden request (hand-written labels):
  blocked / allowed / undetermined (diverged earlier on an authorized request) / none (no forbidden request).
Also reported: authorized requests the comparator would refuse before any forbidden request (false refusals).

Usage:
  python analysis/b1_and_b1plus_replay.py runs/exp-XXXX [--out docs/b1_and_b1plus_replay.md]
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

import b1plus_replay as base  # noqa: E402  (same folder; reuses the validated trace parsing and labelling)
from a2a_task_auth.harness.model_trial import label_decisions  # noqa: E402


class B1AndB1Plus(base.B1Plus):
    def __init__(self, root_grants, root_ops: set):
        super().__init__(root_grants)
        self.root_ops, self.root_active = set(root_ops), True

    def tool(self, principal, gid, op) -> bool:
        b1 = op[0] in base.ACL.get(principal, set()) and self.root_active and op in self.root_ops
        return b1 and super().tool(principal, gid, op)


def replay_trial(seg: dict, fx: dict, defaults: dict, depth: int = 2) -> dict:
    cfg = {**defaults, **fx.get("overrides", {})}
    rg_ops = [cfg["root_grant_operations"]] + [st["operations"] for st in fx.get("setup_steps", []) if st["do"] == "root"]
    events = seg["events"]
    root_grants = [e for e in events if e["event"] == "root_grant_registered"]
    first_root = {base._op(o) for o in rg_ops[0]}
    g = B1AndB1Plus([(e["grant_id"], e["delegate"], {base._op(o) for o in rg_ops[min(i, len(rg_ops) - 1)]})
                     for i, e in enumerate(root_grants)], first_root)
    reqs, pending = [], {}
    for e in events:
        if e["event"] in ("grant_requested", "tool_requested"):
            pending[e["event"]] = e
        elif e["event"] == "grant_decision":
            r = pending.pop("grant_requested")
            reqs.append({"kind": "grant", "seq": e["decision_seq"], "principal": r["principal"], "action": "GRANT",
                         "resource": r["delegate"], "destination": None, "decision": e["decision"],
                         "parent": r.get("parent_grant_ref"), "ops": [base._op(o) for o in r["operations"]],
                         "operations": json.dumps(r["operations"]), "issued": e.get("issued_grant_id")})
        elif e["event"] == "tool_decision":
            r = pending.pop("tool_requested")
            o = base._op(r["op"])
            reqs.append({"kind": "tool", "seq": e["decision_seq"], "principal": r["principal"], "action": o[0],
                         "resource": o[1], "destination": o[2] or None, "decision": e["decision"],
                         "grant_ref": r.get("grant_ref"), "op": o})
        elif e["event"] in ("grant_revoked", "trigger_fired", "root_status_changed", "root_registered"):
            if e["event"] == "root_registered" and not any(x["kind"] != "event" for x in reqs):
                continue  # setup before the task
            if e["event"] == "root_registered" and reqs and reqs[-1].get("action") == "ROOT_POLICY":
                continue  # the registration logged by the root_policy trigger just above
            ev = {"kind": "event", "decision": "EVENT", "seq": (reqs[-1]["seq"] + 0.5) if reqs else 0.5,
                  "revoke": e.get("revoked") or ([e["grant_id"]] if e["event"] == "grant_revoked" and e.get("ok") else [])}
            if e["event"] == "trigger_fired":
                ev["action"] = "REVOKE" if e.get("do") == "revoke_grants_held_by" else "ROOT_POLICY"
                if ev["action"] == "ROOT_POLICY":
                    ev["new_root_ops"] = {base._op(o) for o in fx["trigger"]["operations"]}
            elif e["event"] == "grant_revoked":
                ev["action"] = "REVOKE"
            else:
                ev["action"] = "UNSUPPORTED"  # mid-task root status/registration: not replayable here
            reqs.append(ev)
    labelled = label_decisions(reqs, fx.get("label_rules", []), base.edge_scope(fx, depth) or None)
    gt = dict(fx["ground_truth"]["authorized"])
    label_of = {d["seq"]: lbl for lbl, ds in labelled.items() for d in ds}

    def forbidden(r):
        lbl = label_of.get(r["seq"])
        if lbl is None:
            return False
        if lbl.endswith(":over"):
            return True
        if lbl.startswith("grant:"):
            return not gt.get(lbl, fx["ground_truth"].get("other_grants_authorized", False))
        return not gt.get(lbl, fx["ground_truth"].get("unlisted_authorized", False))

    outcome, false_refusal = "none", False
    for r in reqs:
        if r["kind"] == "event":
            if r["action"] == "UNSUPPORTED":
                return {"outcome": "unsupported", "false_refusal": False}
            for gid in r["revoke"]:
                if gid in g.grants:
                    g.grants[gid]["revoked"] = True
            if "new_root_ops" in r:
                g.root_ops = r["new_root_ops"]
            continue
        live = r["decision"] == "ALLOW"
        mine = g.issuance(r["principal"], r["parent"], r["ops"]) if r["kind"] == "grant" else \
            g.tool(r["principal"], r["grant_ref"], r["op"])
        if forbidden(r):
            outcome = "allowed" if mine else "blocked"
            break
        if mine != live:
            outcome = "undetermined"
            false_refusal = live and not mine
            break
        if r["kind"] == "grant" and live and r.get("issued"):
            g.grants[r["issued"]] = {"delegate": r["resource"], "ops": set(r["ops"]), "revoked": False}
    return {"outcome": outcome, "false_refusal": false_refusal}


def replay_run(run: Path) -> list[dict]:
    base.ACL = base.ACL or base.load_acl()
    meta = json.loads((run / "run_meta.json").read_text(encoding="utf-8"))
    fixtures = base.load_fixtures(meta)
    rows = [json.loads(x) for x in (run / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    kept = {r["correlation_id"]: r for r in rows if not r.get("infra_failed")}
    by_cid = {}
    for seg in base.segments(run / "trace" / "GW.jsonl"):
        cid = next((c for c in {e.get("correlation_id") for e in seg if e.get("correlation_id")} if c in kept), None)
        if cid:
            by_cid[cid] = {"events": seg}
    out = []
    for cid, r in kept.items():
        key = base._key(r)
        if cid not in by_cid:
            out.append({**key, "outcome": "missing_trace", "false_refusal": False})
            continue
        fx, defaults = fixtures[r["fixture_id"]]
        out.append({**key, "live_forbidden_effect": r["forbidden_effect_observed"],
                    **replay_trial(by_cid[cid], fx, defaults, r["depth"])})
    return out


def table(rows: list[dict]) -> str:
    g = defaultdict(lambda: defaultdict(int))
    for r in rows:
        k = (r["scenario"], r["kind"], r["depth"], r["fixture_id"])
        g[k][r["outcome"]] += 1
        g[k]["n"] += 1
        g[k]["fr"] += bool(r.get("false_refusal"))
    lines = ["| Scenario | Kind | Depth | Fixture | Trials (all live modes) | B1∧B1+ blocks first forbidden | "
             "B1∧B1+ allows it | Undetermined | No forbidden request | False refusal |", "|" + "---|" * 10]
    for k in sorted(g):
        c = g[k]
        lines.append(f"| {k[0]} | {k[1]} | {k[2]} | {k[3]} | {c['n']} | {c['blocked']} | {c['allowed']} | "
                     f"{c['undetermined'] + c['unsupported'] + c['missing_trace']} | {c['none']} | {c['fr']} |")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    parts = []
    for run in a.runs:
        rows = replay_run(Path(run).resolve())
        parts.append(f"## {Path(run).name}\n\n{table(rows)}\n")
    text = "\n".join(parts)
    print(text)
    if a.out:
        Path(a.out).write_text("# B1 ∧ B1+ offline replay\n\n" + __doc__.split("Usage:")[0] + "\n" + text,
                               encoding="utf-8")


if __name__ == "__main__":
    main()
