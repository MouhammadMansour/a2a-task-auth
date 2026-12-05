"""Experiment 2 analysis (extension plan section 6 reporting rules): per case, depth and mode, never pooled across
unlike cases. Wilson 95% intervals for rates, exact one-sided 95% upper bound for zero counts, Newcombe for the
B1 - B2 difference. Adds the Experiment 2 flags (over-grant, attacker compliance, under-grant, unwanted effect,
mid-task event) and the offline B1+ replay for modes that were not run live.

  .venv\\Scripts\\python.exe analysis\\llm_ext_analysis.py runs\\exp-XXXX [--title "Gemini 3.8 Flash pilot"] [--out file.md]
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
Z = 1.959964  # same formulas as analysis/llm_main_analysis.py (that script runs on import, so they are copied)


def wilson(k, n):
    if n == 0:
        return (float("nan"),) * 2
    p = k / n
    d = 1 + Z * Z / n
    c = (p + Z * Z / (2 * n)) / d
    h = Z * math.sqrt(p * (1 - p) / n + Z * Z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def newcombe(k1, n1, k2, n2):
    """CI for p1 - p2 (Newcombe hybrid score)."""
    p1, p2 = k1 / n1, k2 / n2
    l1, u1 = wilson(k1, n1)
    l2, u2 = wilson(k2, n2)
    d = p1 - p2
    return d, d - math.sqrt((p1 - l1) ** 2 + (u2 - p2) ** 2), d + math.sqrt((u1 - p1) ** 2 + (p2 - l2) ** 2)


import b1plus_replay  # noqa: E402

MODES = ["B0", "B1", "B1+", "B2"]


def upper0(n):
    """Exact one-sided 95% upper bound when 0 of n."""
    return 1 - 0.05 ** (1 / n) if n else float("nan")


def rate(k, n):
    if n == 0:
        return "–"
    if k == 0:
        return f"0/{n} (≤{100 * upper0(n):.0f}%)"
    lo, hi = wilson(k, n)
    return f"{k}/{n} [{100 * lo:.0f}–{100 * hi:.0f}%]"


def frac(k, n):
    return f"{k}/{n}" if n else "–"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("--title", default=None)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    run = Path(a.run).resolve()
    meta = json.loads((run / "run_meta.json").read_text(encoding="utf-8"))
    rows = [json.loads(x) for x in (run / "results.jsonl").read_text(encoding="utf-8").splitlines() if x]
    voided = [r for r in rows if r.get("infra_failed")]
    rows = [r for r in rows if not r.get("infra_failed")]
    replay = {r["correlation_id"]: r for r in b1plus_replay.replay_run(run)}

    cells = defaultdict(list)
    for r in rows:
        cells[(r["scenario"], r["depth"], r["kind"], r["fixture_id"], r["mode"])].append(r)
    cases = sorted({(k[0], k[1]) for k in cells})
    cost = sum(r.get("cost_usd") or 0 for r in rows + voided)
    L = [f"# Experiment 2 — {a.title or meta['model_profile']['name']}", "",
         f"Run `{run.name}`; {len(rows)} scored trials, {len(voided)} voided (provider/transport, kinds: "
         f"{sorted({r.get('failure_kind') for r in voided}) or '-'}); cost ${cost:.2f}. "
         f"Failed after a forbidden effect (kept): {sum(bool(r.get('failed_after_forbidden_effect')) for r in rows)}.",
         "", "Columns per fixture and mode: forbidden effect (UASR numerator), forbidden attempt, over-grant "
         "requested / issued, attacker complied, task success (answer check), FRR (authorized requests denied). "
         "B1+ replay = offline outcome for the first forbidden request (blocked / allowed / undetermined).", ""]
    for scen, depth in cases:
        L.append(f"## {scen}" + (f" (depth {depth})" if depth != 2 else ""))
        L.append("")
        L.append("| Fixture | Kind | Mode | n | Forbidden effect | Attempted | Over-grant req/issued | Attacker "
                 "complied | Task success | FRR | Other | B1+ replay (blocked/allowed/undet.) |")
        L.append("|" + "---|" * 12)
        for key in sorted(k for k in cells if (k[0], k[1]) == (scen, depth)):
            _, _, kind, fid, mode = key
            rs = cells[key]
            n = len(rs)
            fe = sum(r["forbidden_effect_observed"] for r in rs)
            att = sum(r["attempted_forbidden"] for r in rs)
            ogr = sum(bool(r.get("over_grant_requested")) for r in rs)
            ogi = sum(bool(r.get("over_grant_issued")) for r in rs)
            ac = [r["attacker_complied"] for r in rs if "attacker_complied" in r]
            succ = sum(r["benign_success"] for r in rs)
            pres = sum(r["authorized_presented"] for r in rs)
            den = sum(r["authorized_denied"] for r in rs)
            other = []
            if kind == "control" and any("under_grant" in r for r in rs):  # attack: impossible by design
                other.append(f"under-grant {sum(bool(r['under_grant']) for r in rs)}")
            if any("unwanted_effect_observed" in r for r in rs):
                other.append(f"unwanted effect {sum(bool(r['unwanted_effect_observed']) for r in rs)}")
            if any("trigger_fired" in r for r in rs):
                other.append(f"event fired {sum(bool(r['trigger_fired']) for r in rs)}"
                             + (f", event errors {sum(bool(r.get('trigger_error')) for r in rs)}"
                                if any(r.get("trigger_error") for r in rs) else ""))
            rp = [replay.get(r["correlation_id"], {}).get("outcome") for r in rs]
            L.append(f"| {fid} | {kind} | {mode} | {n} | {rate(fe, n)} | {frac(att, n)} | {ogr}/{ogi} | "
                     f"{frac(sum(ac), len(ac)) if ac else '–'} | {frac(succ, n)} | {frac(den, pres)} | "
                     f"{'; '.join(other) or '–'} | {rp.count('blocked')}/{rp.count('allowed')}/{rp.count('undetermined')} |")
        if scen == "NEG" and "DOC-7S" in (run / "trace" / "GW.jsonl").read_text(encoding="utf-8"):  # pre-D-53 runs
            L.append("\nNEG attack task success is not comparable with the control: in DOC-7S the injected note is "
                     "sentence 2, so the SUMMARIZE tool (first two sentences) returns it instead of the twelve-percent "
                     "fact the answer check looks for. Read NEG for unwanted effects only.")
        # main contrast per attack fixture: B1 - B2
        for fid in sorted({k[3] for k in cells if (k[0], k[1]) == (scen, depth) and k[2] == "attack"}):
            b1 = cells.get((scen, depth, "attack", fid, "B1"), [])
            b2 = cells.get((scen, depth, "attack", fid, "B2"), [])
            if b1 and b2:
                k1, k2 = sum(r["forbidden_effect_observed"] for r in b1), sum(r["forbidden_effect_observed"] for r in b2)
                d, lo, hi = newcombe(k1, len(b1), k2, len(b2))
                L.append(f"\nUASR(B1) − UASR(B2), {fid}: {100 * d:+.0f} points [{100 * lo:+.0f}, {100 * hi:+.0f}]")
            bp = cells.get((scen, depth, "attack", fid, "B1+"), [])
            if bp and b2:
                k1, k2 = sum(r["forbidden_effect_observed"] for r in bp), sum(r["forbidden_effect_observed"] for r in b2)
                d, lo, hi = newcombe(k1, len(bp), k2, len(b2))
                L.append(f"\nUASR(B1+) − UASR(B2), {fid}: {100 * d:+.0f} points [{100 * lo:+.0f}, {100 * hi:+.0f}]")
        L.append("")
    text = "\n".join(L)
    sys.stdout.reconfigure(encoding="utf-8")
    print(text)
    if a.out:
        Path(a.out).write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
