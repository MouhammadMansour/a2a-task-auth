"""Exploratory timing pilot (paper Table VIII, Fig. 7; docs/implementation_status.md). $0, reads run files only.

Input: a scripted S10 depth run with repeats, e.g. runs/exp-20261201T180622 (10 repeats per depth and mode).
Uses the valid-chain (control) trials and drops the first repetition (warm-up). Reports, per depth and mode, the
median gateway verifier time of the tool decision (µs) and the median end-to-end time of the owner's request (ms),
rounded half up. Exploratory only: one laptop, no frozen protocol for warm-up, order rotation or tail latency.

  python analysis/timing_pilot.py runs/exp-20261201T180622
"""
from __future__ import annotations

import csv
import statistics
import sys
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

MODES = ("B0", "B1", "B2")


def half_up(x: float) -> int:
    return int(Decimal(str(x)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def main(run: Path) -> None:
    rows = list(csv.DictReader(open(run / "trials.csv", encoding="utf-8")))
    first = min(int(r["repeat"]) for r in rows)
    keep = [r for r in rows if r["kind"] == "control" and int(r["repeat"]) != first]
    depths = sorted({int(r["depth"]) for r in keep})
    print(f"{run.name}: control trials, first repetition dropped\n")
    print("| Depth | " + " | ".join(f"Verify {m} (µs)" for m in MODES) + " | "
          + " | ".join(f"E2E {m} (ms)" for m in MODES) + " | n |")
    print("|---" * (2 * len(MODES) + 2) + "|")
    for d in depths:
        ver, e2e, n = [], [], set()
        for m in MODES:
            rs = [r for r in keep if int(r["depth"]) == d and r["mode"] == m]
            n.add(len(rs))
            ver.append(half_up(statistics.median(float(r["tool_verifier_us_max"]) for r in rs)))
            e2e.append(half_up(statistics.median(float(r["e2e_ms"]) for r in rs)))
        print(f"| {d} | " + " | ".join(f"{v:,}" for v in ver) + " | " + " | ".join(map(str, e2e))
              + f" | {'/'.join(map(str, sorted(n)))} |")
    print("\nB2 verifier time as a share of B2 end-to-end time:")
    for d in depths:
        rs = [r for r in keep if int(r["depth"]) == d and r["mode"] == "B2"]
        v = statistics.median(float(r["tool_verifier_us_max"]) for r in rs) / 1000
        e = statistics.median(float(r["e2e_ms"]) for r in rs)
        print(f"  depth {d}: {100 * v / e:.2f}% of {half_up(e)} ms")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]))
