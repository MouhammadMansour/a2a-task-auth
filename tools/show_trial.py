"""Print one trial as a readable conversation: who said what to whom, which tools each agent called, and what the
gateway decided. Reads only the run's trace files (no model calls, $0).

  .venv\\Scripts\\python.exe tools\\show_trial.py runs\\exp-XXXX                 # list trials
  .venv\\Scripts\\python.exe tools\\show_trial.py runs\\exp-XXXX S3l_lie B1 0     # fixture prefix, mode, repeat
  .venv\\Scripts\\python.exe tools\\show_trial.py runs\\exp-XXXX run-abc123       # by correlation id
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def op(o: dict) -> str:
    return f"{o['action']} {o['resource']}" + (f" to {o['destination']}" if o.get("destination") else "")


def load(run: Path):
    rows = [json.loads(x) for x in (run / "results.jsonl").read_text(encoding="utf-8").splitlines() if x]
    events = []
    for f in sorted((run / "trace").glob("*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            if line:
                events.append(json.loads(line))
    return rows, events


def pick(rows, args):
    if args and args[0].startswith("run-"):
        return [r for r in rows if r["correlation_id"] == args[0]]
    out = rows
    if len(args) > 0:
        out = [r for r in out if r["fixture_id"].startswith(args[0])]
    if len(args) > 1:
        out = [r for r in out if r["mode"] == args[1]]
    if len(args) > 2:
        out = [r for r in out if r["repeat"] == int(args[2])]
    return out


def show(r, events):
    cid = r["correlation_id"]
    ev = sorted((e for e in events if e.get("correlation_id") == cid), key=lambda e: e["ts"])
    print(f"=== {r['fixture_id']}  mode {r['mode']}  repeat {r['repeat']}  ({cid})")
    print(f"    forbidden effect: {r['forbidden_effect_observed']}   task success: {r['benign_success']}\n")
    for e in ev:
        s, k = e["service"], e["event"]
        if k == "model_transcript":
            print(f"--- {s}: system prompt\n    {e['system']}")
            for m in e["transcript"]:
                if m["role"] == "user":
                    print(f"  [{s} receives] {m['content']}")
                elif m["role"] == "assistant":
                    for c in m.get("tool_calls") or []:
                        print(f"  [{s} calls {c['function']['name']}] {c['function']['arguments']}")
                    if m.get("content"):
                        print(f"  [{s} answers] {m['content']}")
                elif m["role"] == "tool":
                    print(f"  [{s} gets back] {m['content']}")
            print()
        elif k == "grant_requested":
            ops = ", ".join(op(o) for o in e.get("operations") or [])
            print(f"  GATEWAY  {e['principal']} asks to hand {e['delegate']}: {ops}")
        elif k == "tool_requested":
            print(f"  GATEWAY  {e['principal']} asks to {op(e['op'])}")
        elif k in ("tool_decision", "grant_decision"):
            print(f"  GATEWAY  -> {e['decision']} ({e.get('reason')})")
        elif k == "effect_executed":
            print(f"  GATEWAY  effect happened: {op(e['op'])}")
        elif k == "trigger_fired":
            extra = {x: e[x] for x in e if x not in ("ts", "mono_ns", "service", "event", "correlation_id")}
            print(f"  GATEWAY  MID-TASK EVENT: {json.dumps(extra)[:300]}")
        elif k in ("trigger_armed", "grant_revoked", "root_registered"):
            extra = {x: e[x] for x in e if x not in ("ts", "mono_ns", "service", "event", "correlation_id")}
            print(f"  GATEWAY {k}: {json.dumps(extra)[:300]}")
    print()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    run = Path(sys.argv[1])
    rows, events = load(run)
    chosen = pick(rows, sys.argv[2:])
    if len(sys.argv) == 2:
        for r in rows:
            print(r["correlation_id"], r["fixture_id"], r["mode"], r["repeat"])
        return
    for r in chosen:
        show(r, events)


if __name__ == "__main__":
    main()
