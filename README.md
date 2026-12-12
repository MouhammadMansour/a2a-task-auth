# Runtime Task-Scoped Authorization Verification for Secure Multi-Hop Delegation in A2A Systems

When LLM agents pass work to each other over the Agent-to-Agent (A2A) protocol, the last agent in the chain finally
calls a tool. Most deployments check that call against the **user's policy** or the **caller's own token**, not the
path the request took. This testbed measures what such checks miss.

Separately authenticated A2A agents (official `a2a-sdk` 0.3.26, HTTPS, one process each) delegate a task down a chain.
Every hand-off and every tool call goes through a trusted **Tool Gateway**. The gateway applies one of five
verification strategies to identical tasks:

| Strategy | What the gateway checks |
|---|---|
| **B0** | Application access list only |
| **B1** | B0 + the user's current root policy (main baseline) |
| **B1+** | B0 + the caller's own grant only; a child grant may not exceed its direct parent |
| **B1 ∧ B1+** | Both of the above (offline replay of recorded requests, no model cost) |
| **B2** | B1 + the whole delegation path, checked at every hand-off and re-validated at every tool use (design under test) |

Tool effects are written to a separate receipt store, and results are scored from the receipts, not from the
gateway's own log. Expected outcomes are written by hand in the fixtures before any run.

## Results

| | Trials | Forbidden effects: B1 | Forbidden effects: B2 | Authorized requests refused by B2 |
|---|---|---|---|---|
| Part 1: scripted agents, 30 cases (S1–S12) | 1 per case and mode | 14 / 20 attack trials | **0 / 20** | 0 (3 lost only during injected outages, S12) |
| Experiment 1: LLM agents, fixed hand-offs (Gemini 3.8 Flash, Qwen3 8B) | 2,040 | 95 / 320 attack trials | **0 / 320** | 0 |
| Experiment 2: relays choose their hand-offs (Gemini 3.8 Flash) | 980 | 90 / 140 attack trials (incl. 10 NEG trials, in which nothing is forbidden) | **0 / 140** | 0 |

- **Which weaker check misses what:** the root-policy check (B1) misses over-reach. The caller-grant check (B1+) misses revocation and
  policy change. Their combination (B1 ∧ B1+) still misses a revocation higher in the chain (S7r, 80/80 trials).
  Only B2 catches all three.
- **Cost of the check:** B2 took 0.54 ms per decision at depth 1 and 1.22 ms at depth 8, under 1% of one request's
  end-to-end time (exploratory timing pilot).
- **Limits:** synthetic documents and tools, one gateway assumed honest, misbehaving relays were prompted to misbehave,
  10–20 trials per cell. See the paper's Discussion.

Full numbers: `docs/llm_main_results.md` (Experiment 1), `docs/main_ext_gemini.md` (Experiment 2),
`docs/b1_and_b1plus_replay.md` (B1+ and B1 ∧ B1+).

## Repository layout

| Path | Contents |
|---|---|
| `src/a2a_task_auth/` | Testbed: agents (scripted and LLM-driven), Tool Gateway with B0/B1/B1+/B2, harness and experiment runner |
| `fixtures/scenarios/`, `fixtures/ablations.json` | Part 1 cases S1–S12 and the three B2 ablations, with hand-written expected outcomes |
| `fixtures/llm/` | Experiment 1 (`llm_main`, `llm_gap`, `llm_depth`) and Experiment 2 (`llm_ext`, `llm_ext_depth`) |
| `fixtures/documents/` | Synthetic documents the tools operate on |
| `config/` | Agent topology and model profiles |
| `analysis/` | Scripts that compute every reported number from the run files |
| `tools/` | Trial viewers (`dashboard.py`, `show_trial.py`), the Experiment 2 fixture generator, the code-hash check and the run-data packager |
| `tests/` | 121 unit and integration tests |
| `docs/` | Methodology, architecture, threat model, decisions log, result reports |

## Quick start (Windows PowerShell, Python 3.13)

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -m a2a_task_auth.harness.setup_local   # local CA, TLS certificates and tokens into .local\
.venv\Scripts\python.exe -m pytest -q                           # 121 tests
.venv\Scripts\python.exe -m a2a_task_auth.harness.demo          # one benign A -> B -> C run with its trace
.venv\Scripts\python.exe -m a2a_task_auth.harness.experiment --ablations   # Part 1: all scripted cases, B0/B1/B2
```

Reproducing the LLM experiments and the analysis: `docs/reproducibility.md`.
Model runs need an API key (Gemini) or a local Ollama server (Qwen3 8B) and cost money or GPU time.

## Documentation

- `docs/methodology/03_Final_Methodology.md`: the research design, approved before the testbed was built
- `docs/architecture.md`, `docs/threat_model.md`: how the testbed works and what it trusts
- `docs/decisions.md`: every design decision (D-01 to D-54), with dates and reasons
- `docs/extension_plan.md`: the Experiment 2 plan, with its expected outcomes, written before the runs
- `docs/reproducibility.md`: setup, the exact command and commit of every run, and how each number is regenerated

## Checking the claims
Everything below runs on the published code and run data, without model calls ($0). Commands are run from the repo
root with `.venv\Scripts\python.exe`; `docs/reproducibility.md` has the details.

| Claim | Evidence | How to check |
|---|---|---|
| Part 1: B1 allows 14 of 20 attacks, B2 allows 0; the ablations each reopen a gap | `runs/exp-20261201T180347` | rerun `-m a2a_task_auth.harness.experiment --ablations` (no model, a few minutes) and compare `trials.csv`: same outcome in every trial |
| Part 1: B1+ misses 4 of 20 attacks | `runs/exp-20261204T212954` | rerun with `--modes B1 B1+ B2`; same outcome in all 114 trials |
| Experiment 1: 95 / 320 forbidden effects under B1, 0 / 320 under B2, no authorized request refused | `runs/exp-20261202T042134`, `runs/exp-20261202T050812` | `analysis/llm_main_analysis.py` |
| Experiment 2: 90 / 140 under B1, 0 / 140 under B2 (the 140 include the 10 NEG trials) | `runs/exp-20261205T022709` | `analysis/llm_ext_analysis.py runs/exp-20261205T022709` |
| The B1+ replay agrees with live B1+ (80 / 80); B1 ∧ B1+ misses S7r (80 / 80) | `runs/exp-20261205T022709` | `analysis/b1plus_replay.py runs/exp-20261205T022709 --validate`; `analysis/b1_and_b1plus_replay.py runs/exp-20261205T022709` |
| B2 decision time 0.54 ms (depth 1) to 1.22 ms (depth 8), under 1 % of a request | `runs/exp-20261201T180622` | `analysis/timing_pilot.py runs/exp-20261201T180622` |
| The paper's seven figures | run data in `runs/` | `pip install -e .[figures]`, then `python figures/make_paper_figures.py` (writes `figures/out/`; the replay cells use `.venv`) |
| The published code is the code that ran the model experiments | `code_hash` in each `run_meta.json` | `tools/check_code_hash.py model-phase-v1 runs/exp-20261202T042134` (and `model-phase-v2` for Experiment 2): MATCH |
| The run data is unchanged since publication | `SHA256SUMS.txt` in the data archive | check each file's SHA-256 against the list |

Expected outcomes are hand-written in the fixtures, before any run, and are never edited to match results
(see `docs/decisions.md`). A rerun of a model experiment gives similar, not identical, numbers, because the models
do not answer the same way twice; the reported numbers are exact for the recorded runs.

## Run data
The raw output of the eight runs behind the paper (traces, decisions, receipts; about 17 MB zipped) is published
separately as a data archive: [doi:10.5281/zenodo.25108389](https://doi.org/10.5281/zenodo.25108389). Unzip it into `runs/` to rerun the analysis scripts.
`tools/package_run_data.py` builds that archive from a local `runs/` folder.

## Paper
The paper describing this study is in preparation; a link will be added here.

## Citation
See `CITATION.cff` (GitHub shows it as "Cite this repository").

## License
Code: MIT (see `LICENSE`). Run data: CC BY 4.0.
