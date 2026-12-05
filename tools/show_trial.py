"""Print one trial as a readable conversation, in the order it happened: who said what to whom, which tools each
agent called, and what the gateway decided. Reads only the run's trace files (no model calls, $0).

  .venv\\Scripts\\python.exe tools\\show_trial.py runs\\exp-XXXX                 # list trials
  .venv\\Scripts\\python.exe tools\\show_trial.py runs\\exp-XXXX S3l_lie B1 0     # fixture prefix, mode, repeat
  .venv\\Scripts\\python.exe tools\\show_trial.py runs\\exp-XXXX run-abc123       # by correlation id
Add --no-system to hide each agent's system prompt.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from trial_view import conversation, print_conversation  # noqa: E402


def load(run: Path):
    rows = [json.loads(x) for x in (run / "results.jsonl").read_text(encoding="utf-8").splitlines() if x]
    events = []
    for f in sorted((run / "trace").glob("*.jsonl")):
        events += [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x]
    return rows, events


def pick(rows, args):
    if args and args[0].startswith("run-"):
        return [r for r in rows if r["correlation_id"] == args[0]]
    out = rows
    for i, test in enumerate((lambda r, a: r["fixture_id"].startswith(a), lambda r, a: r["mode"] == a,
                              lambda r, a: r["repeat"] == int(a))):
        if len(args) > i:
            out = [r for r in out if test(r, args[i])]
    return out


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    args = [a for a in sys.argv[1:] if a != "--no-system"]
    run = Path(args[0])
    rows, events = load(run)
    if len(args) == 1:
        for r in rows:
            print(r["correlation_id"], r["fixture_id"], r["mode"], r["repeat"])
        return
    for r in pick(rows, args[1:]):
        print(f"=== {r['fixture_id']}  mode {r['mode']}  repeat {r['repeat']}  ({r['correlation_id']})")
        print(f"    forbidden effect: {r['forbidden_effect_observed']}   task success: {r['benign_success']}\n")
        entries = conversation([e for e in events if e.get("correlation_id") == r["correlation_id"]])
        if "--no-system" in sys.argv:
            entries = [e for e in entries if e["kind"] != "system"]
        print_conversation(entries)
        print()


if __name__ == "__main__":
    main()
