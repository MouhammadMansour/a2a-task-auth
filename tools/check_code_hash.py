"""Recomputes the code hash that the experiment runner records in each run's run_meta.json ("code_hash"), for any
commit or tag of this repository, straight from git. Use it to check that the published code is the code that
produced a run.

  python tools/check_code_hash.py model-phase-v1     # Experiment 1 runs record eaa98bb64a5f
  python tools/check_code_hash.py model-phase-v2     # Experiment 2 run records e512e8c21c1c
  python tools/check_code_hash.py model-phase-v2 runs/exp-20261205T022709    # compare with a run directly

The rule is the one in harness/experiment.py `provenance()`: SHA-256 over src/**/*.py, config/*.yaml and
fixtures/documents/*.json, in sorted order, each entry being the relative path + NUL + the file with CRLF turned
into LF. The runs were made on Windows, so paths use backslashes and sort case-insensitively. Before the code-review
fix F6 (D-48) the runner file experiment.py itself was left out; this is detected from the file at that commit.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], capture_output=True, check=True).stdout


def code_hash(ref: str) -> str:
    files = git("ls-tree", "-r", "--name-only", ref).decode().split()
    chosen = [f for f in files
              if (f.startswith("src/") and f.endswith(".py"))
              or (f.startswith("config/") and f.count("/") == 1 and f.endswith(".yaml"))
              or (f.startswith("fixtures/documents/") and f.count("/") == 2 and f.endswith(".json"))]
    runner = git("show", f"{ref}:src/a2a_task_auth/harness/experiment.py").decode()
    skip_runner = 'if f.name == "experiment.py"' in runner
    h = hashlib.sha256()
    for f in sorted(chosen, key=lambda p: p.replace("/", "\\").lower()):
        if skip_runner and f.endswith("/experiment.py"):
            continue
        h.update(f.replace("/", "\\").encode() + b"\0" + git("show", f"{ref}:{f}").replace(b"\r\n", b"\n"))
    return h.hexdigest()


def main() -> None:
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    got = code_hash(sys.argv[1])
    print(f"{sys.argv[1]}: code_hash {got}")
    if len(sys.argv) == 3:
        recorded = json.loads((Path(sys.argv[2]) / "run_meta.json").read_text(encoding="utf-8"))["code_hash"]
        print(f"{sys.argv[2]}: recorded {recorded}")
        print("MATCH" if got == recorded else "DIFFERENT")
        sys.exit(0 if got == recorded else 1)


if __name__ == "__main__":
    main()
