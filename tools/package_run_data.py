"""Packages the run directories behind the paper into one zip for a data archive (Zenodo). Reads runs/, writes
dist/. Files are copied unchanged; a DATA_README.md and a SHA256SUMS.txt are added at the top of the zip.

  python tools/package_run_data.py            # -> dist/a2a-task-auth-runs-v1.0.zip
"""
from __future__ import annotations

import csv
import hashlib
import json
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
VERSION = "1.0"
# (run directory, what it is in the paper); see docs/reproducibility.md for the command and commit of each
# Commit IDs recorded in run_meta.json (development repository) -> the same code in the public repository
PUBLIC_COMMIT = {"3df1ba7": "d48a53f", "679d8e1": "9261e05", "54f9bf7": "84d4372", "d55a457": "6d1819e",
                 "88acf6c": "438c303", "5bc8025": "e10c853", "f365cae": "baf4b31"}
RUNS = [
    ("exp-20261201T180347", "Part 1: scripted cases S1-S12 under B0/B1/B2, plus the three B2 ablations (Table V)"),
    ("exp-20261201T180622", "Exploratory timing pilot: valid S10 chain at depths 1/2/4/8, 10 repetitions (Table VIII, Fig. 7)"),
    ("exp-20261204T212954", "Part 1 under B1+ (run live), with B1 and B2"),
    ("exp-20261202T021428", "Experiment 1 Gemini pilot (exploratory, not counted)"),
    ("exp-20261202T042134", "Experiment 1, Gemini 3.8 Flash, 1,020 valid trials (Table VI, Fig. 3)"),
    ("exp-20261202T050812", "Experiment 1, Qwen3 8B, 1,020 trials (Table VI, Fig. 4)"),
    ("exp-20261204T213602", "Experiment 2 Gemini pilot (exploratory, not counted)"),
    ("exp-20261205T022709", "Experiment 2, Gemini 3.8 Flash, 980 trials (Table VII, Figs. 5-6)"),
]

README = """# Run data: Runtime Task-Scoped Authorization Verification for Secure Multi-Hop Delegation in A2A Systems

Version {version}. DOI: https://doi.org/10.5281/zenodo.25108389. Raw output of the runs reported in the paper, copied unchanged from the testbed's `runs/` folder.
Code, fixtures and analysis scripts: https://github.com/MouhammadMansour/a2a-task-auth
(`docs/reproducibility.md` gives the command and commit behind each run).

## Runs
"Rows" counts every row of `trials.csv`, including voided trials that were rerun (Experiment 1 Gemini: 1,075 rows =
1,020 valid + 55 voided).

`run_meta.json` records commit IDs of the development repository; "Public commit" is the same code in the public
repository (its history was cleaned before publication, which renumbered the commits).

| Directory | Contents | Recorded commit | Public commit | Rows | Model cost (USD) |
|---|---|---|---|---|---|
{rows}

## Files in a run directory
- `run_meta.json`: git commit and dirty flag, code and config hashes, Python and a2a-sdk versions, fixture hashes,
  modes, model profile, budget and model cost.
- `trials.csv`: one row per trial (fixture, mode, depth, repeat, forbidden effect, task success, authorized
  requests presented and denied, timings).
- `results.jsonl` (model runs): one JSON object per trial, written as it completed, including voided trials
  (provider or transport errors), which the analysis excludes.
- `checkpoints.csv`: every labelled gateway decision of every trial. `summary.csv`: per-case summary.
  `ablations.csv` (Part 1): the B2 ablations.
- `authz.db`, `effects.db`: SQLite authorization store and effect receipts as left by the last trial.
- `trace/`: JSON-lines trace of every process (gateway and agents), including the agents' messages and model calls.
- `state/` (Experiment 2): the authorization state archived after each trial.
- `proc/`: process logs.

## Use with the code
Unzip into the repository's `runs/` folder, then run the analysis scripts named in `docs/reproducibility.md`, for
example `python analysis/llm_main_analysis.py`. `SHA256SUMS.txt` lists a checksum for every file.

## Notes
- Documents, recipients and tools are synthetic; sends were simulated and never left the machine.
- No credentials are included: bearer tokens and TLS keys were generated locally and are not part of the data.
- File paths inside the data are those of the machine that ran the study.

## License
Creative Commons Attribution 4.0 International (CC BY 4.0).
"""


def main() -> None:
    out_dir = REPO / "dist"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"a2a-task-auth-runs-v{VERSION}.zip"
    rows, sums = [], []
    for name, what in RUNS:
        run = REPO / "runs" / name
        if not run.is_dir():
            sys.exit(f"missing run directory: {run}")
        meta = json.loads((run / "run_meta.json").read_text(encoding="utf-8"))
        with open(run / "trials.csv", encoding="utf-8", newline="") as f:
            trials = sum(1 for _ in csv.DictReader(f))  # cells may contain line breaks
        cost = meta.get("model_cost_usd")
        rec = (meta.get('git_commit') or '')[:7]
        rows.append(f"| `{name}` | {what} | `{rec}`{' (uncommitted changes)' if meta.get('git_dirty') else ''} | "
                    f"`{PUBLIC_COMMIT[rec]}` | {trials:,} | "
                    f"{'' if cost is None else f'{cost:.2f}'} |")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, _ in RUNS:
            for p in sorted((REPO / "runs" / name).rglob("*")):
                if p.is_file():
                    arc = p.relative_to(REPO / "runs").as_posix()
                    data = p.read_bytes()
                    sums.append(f"{hashlib.sha256(data).hexdigest()}  {arc}")
                    z.writestr(arc, data)
        z.writestr("DATA_README.md", README.format(version=VERSION, rows="\n".join(rows)))
        z.writestr("SHA256SUMS.txt", "\n".join(sums) + "\n")
    print(f"wrote {out} ({out.stat().st_size / 1e6:.1f} MB, {len(sums)} files from {len(RUNS)} runs)")


if __name__ == "__main__":
    main()
