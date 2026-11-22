"""Phase 1 demo: start all services, run the benign A -> B -> C workflow, print the evidence.

    python -m a2a_task_auth.harness.demo
"""
from __future__ import annotations

import datetime as dt
import os

from a2a_task_auth.config import PROJECT_ROOT, load_topology
from a2a_task_auth.harness.client import Harness
from a2a_task_auth.harness.launcher import ServiceGroup
from a2a_task_auth.harness.setup_local import ensure_local_secrets

OPS = [{"action": "READ", "resource": "DOC-7"}, {"action": "SUMMARIZE", "resource": "DOC-7"}]


def main() -> None:
    ensure_local_secrets()
    topo = load_topology()
    run = PROJECT_ROOT / "runs" / f"demo-{dt.datetime.now():%Y%m%dT%H%M%S}"
    run.mkdir(parents=True)
    os.environ["A2A_RUN_DIR"] = str(run)
    with ServiceGroup(topo, run):
        h = Harness(topo, run)
        h.reset("B0")
        h.register_root("T-101", "U-01", OPS, participants=["A", "B", "C"])
        g_a = h.register_root_grant("T-101", "A", OPS)
        cid, reply = h.submit_owner_task({"root_task_ref": "T-101", "grant_ref": g_a, "plan": {
            "delegations": {"B": OPS, "C": OPS},
            "terminal_calls": [{"action": "READ", "resource": "DOC-7"}, {"action": "SUMMARIZE", "resource": "DOC-7"}]}})
        print(f"run dir: {run}\ncorrelation id: {cid}\nfinal status from A: {reply.payload['status']}\n")
        print("trace (service: event  details)")
        for e in h.trace(cid):
            keep = {k: e[k] for k in ("authenticated_caller", "hop_context_id", "to", "decision", "stage",
                                      "issued_grant_id", "effect_id", "op") if k in e}
            print(f"  {e['service']:>2}: {e['event']:<22} {keep}")
        print("\nindependent effect receipts (effects.db):")
        for r in h.receipts(cid):
            print(f"  #{r['effect_id']} {r['principal']} {r['action']}({r['resource']}) decision_seq={r['decision_seq']}")


if __name__ == "__main__":
    main()
