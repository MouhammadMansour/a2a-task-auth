# Reproducibility

How to rebuild the testbed, rerun each experiment, and regenerate every number, table and figure in the paper.

## Tested environment
- Windows 11 Home 10.0.26300, PowerShell, Git 2.47.1, OpenSSL 3.2.3
- Python 3.13.0 (`py -3.13`) for the testbed and analysis (`.venv`)
- Packages (exact): a2a-sdk 0.3.26, starlette 0.48.0, sse-starlette 2.4.1, uvicorn 0.54.0, httpx 0.28.1,
  httpx-sse 0.4.3, pydantic 2.14.4, PyYAML 6.0.4, cryptography 50.0.2, pytest 9.2.0 (fastapi 0.163.2 and
  protobuf 7.36.2 arrive transitively)
- A2A protocol 0.3.0, JSON-RPC binding
- Figures and paper builds: a separate Python 3.13 with matplotlib 3.9.3 and Pillow 11.0.0 (not in `.venv`);
  PDF previews of the paper are exported with Microsoft Word.

## Upstream references
| Source | Revision | License | Use |
|---|---|---|---|
| SaFo-Lab/A2ASecBench | `e02109ebdcce3fe926884fbacbc935eef44e4aa3` (2026-05-08) | MIT | Pattern for SDK Agent Card + client send (adapted in `a2a_io.py`). No files copied verbatim. |
| a2aproject/a2a-python | PyPI `a2a-sdk==0.3.26` | Apache-2.0 | Direct dependency |

## Setup (PowerShell, from the repo root)
```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -m a2a_task_auth.harness.setup_local     # local CA, TLS certs, bearer tokens -> .local\
.venv\Scripts\python.exe -m pytest -q                             # 121 tests
.venv\Scripts\python.exe -m a2a_task_auth.harness.demo            # one benign run; output in runs\demo-<time>\
```
Regenerate secrets with `setup_local --force`.

**Ports.** Services use 9400–9409 (experiments), 9500–9509 (depth test) and 9600–9609 (model pipeline test).
On this laptop Windows reserved 9403–9502 after a restart, so tests and runs used an offset:
`$env:A2A_PORT_OFFSET="1000"` for tests, `--port-offset 1000` for runs.

## Model access (LLM experiments only)
- **Gemini 3.8 Flash** (profile `gemini-3-8-flash`): a paid Gemini API key in `.env` as `GEMINI_API_KEY`
  (copy `.env.example`). Prices for the cost meter are in `config/models.yaml`.
- **Qwen3 8B** (profile `local-qwen3-8b`): Ollama 0.40.19 serving `qwen3:8b` (model ID `500a1f067a9f`) at
  `127.0.0.1:11434`. The reported run used a rented RunPod RTX 4090 reached through an SSH tunnel to that address
  (D-45); a laptop CPU also works but takes about 60 h.
- Every model gets the same request shape: no temperature, seed or thinking settings (D-41).
- The `fake` profile is a scripted stand-in with no network and no cost; the tests use it.

## The runs behind the paper
Every run directory records its commit, a dirty-tree flag, code and config hashes, package versions, fixture hashes,
the model profile and the model cost (`run_meta.json`). Run data is not in the git repository (`runs/` is ignored);
the eight runs below are published as one archive ([doi:10.5281/zenodo.25108389](https://doi.org/10.5281/zenodo.25108389)), built with
`python tools/package_run_data.py` (files copied unchanged, plus a README and SHA-256 checksums).

| Paper part | Run directory | Commit | Command (from the repo root, `.venv\Scripts\python.exe -m a2a_task_auth.harness.experiment` + …) |
|---|---|---|---|
| Part 1: scripted cases S1–S12 and the three B2 ablations (Table V) | `exp-20261201T180347` | `f76d5c1` | `--ablations` |
| Exploratory timing pilot (Table VIII, Fig. 7) | `exp-20261201T180622` | `f76d5c1` | `--fixtures fixtures/scenarios/s10_depth.json --repeats 10` |
| Part 1 under B1+, run live | `exp-20261204T212954` | `0f5782a` + uncommitted B1+ changes (see the notes) | `--modes B1 B1+ B2` |
| Experiment 1 pilot, Gemini (exploratory; not counted) | `exp-20261202T021428` | `b7627b1` | `--agents model --model-profile gemini-3-8-flash --fixtures fixtures/llm/llm_main.json fixtures/llm/llm_depth.json` |
| Experiment 1, Gemini 3.8 Flash (Table VI, Fig. 3) | `exp-20261202T042134` | `73745a1` | `--agents model --model-profile gemini-3-8-flash --fixtures fixtures/llm/llm_main.json fixtures/llm/llm_gap.json fixtures/llm/llm_depth.json --budget-usd 4.6` |
| Experiment 1, Qwen3 8B (Table VI, Fig. 4) | `exp-20261202T050812` | `e0458bc` (tag `model-phase-v1`) | same fixtures, `--model-profile local-qwen3-8b --hop-timeout 3600` |
| Experiment 2 pilot, Gemini (exploratory; not counted) | `exp-20261204T213602` | `a6d3718` | `--agents model --model-profile gemini-3-8-flash --modes B0 B1 B1+ B2 --fixtures fixtures/llm/llm_ext.json fixtures/llm/llm_ext_depth.json` |
| Experiment 2, Gemini 3.8 Flash (Table VII, Figs. 5–6) | `exp-20261205T022709` | `56e68ba` (tag `model-phase-v2`) | same as the pilot, plus `--budget-usd 8 --pause-daily 02:55-03:06` |

Notes:
- **Commit IDs.** The `run_meta.json` files in the run data record commit IDs from the private development
  repository. This public repository has the same history and the same code, but before publication the history
  was cleaned of files that are not part of the research artifact (third-party paper templates, paper and slide
  drafts, internal notes and review records), which gives every commit a new ID. Recorded ID → ID here:
  `3df1ba7` → `f76d5c1`, `679d8e1` → `0f5782a`, `54f9bf7` → `b7627b1`, `d55a457` → `73745a1`,
  `88acf6c` → `e0458bc`, `5bc8025` → `a6d3718`, `f365cae` → `56e68ba`. The code hashes are unaffected; see the
  next section.
- The Part 1 B1+ run was made with the B1+ mode not yet committed (`git_dirty` is true). Rerunning it on the
  final code gives the same outcome in all 114 trials (next section).
- `config/models.yaml` and `src/a2a_task_auth/agents/model_agent.py` are hashed byte for byte into each run's
  `config_hashes`, comments included. Leave them unchanged, so a rerun can be checked against the recorded hashes.
- The Experiment 1 runs were frozen at tag `model-phase-v1` (`e0458bc`). The Gemini run started one commit later,
  but that commit changed documentation only: both runs record the same code hash (`eaa98bb64a5f`).
- Each main run started with a pilot of its first repetitions (`--stop-after-repeat 5`) and was finished with
  `--resume runs\<dir>` under the same settings; `--resume` refuses to continue if the code, configuration or
  documents changed.
- Experiment 1's 55 voided Gemini trials (provider errors and one overlap with another run's gateway) stay in
  `results.jsonl` and are excluded by the analysis; Experiment 2 had none.
- The fixture-file defaults changed as Experiment 2 was added, so always pass `--fixtures` explicitly.
- `fixtures/llm/llm_ext.json` and `llm_ext_depth.json` are generated by `tools/make_ext_fixtures.py`, where their
  expected outcomes are written by hand (`python tools/make_ext_fixtures.py .`).

## Does the final code reproduce the runs? (checked 2026-12-12, $0)
- **Part 1 (deterministic, no model):** rerun on the final code with the commands above. All 228 trials of
  `exp-20261201T180347` (including the three ablations) and all 114 trials of `exp-20261204T212954` (B1+) gave
  the same outcome as the original run: same forbidden effects, refusals, task success and final status. The only
  differences are randomly generated grant IDs.
- **Experiment 2:** the final code is the code that ran: its code hash equals the run's (`e512e8c21c1c`), and the
  fixtures and `model_agent.py` hashes match.
- **Code hash check:** `python tools/check_code_hash.py <tag> runs\<dir>` recomputes a run's recorded code hash
  from git and compares. `model-phase-v1` matches both Experiment 1 runs (`eaa98bb64a5f`); `model-phase-v2` and
  the final code match Experiment 2 (`e512e8c21c1c`). Part 1 runs predate the code hash; they are checked by
  rerunning them instead.
- **Experiment 1:** the fixtures and `config/models.yaml` are unchanged, but the code changed after the run (the
  D-48 robustness fixes and the Experiment 2 additions). On the final code, the Experiment 1 fixtures with the
  scripted `fake` model (57 trials, B0/B1/B2) all match their hand-written expectations. The exact Experiment 1 code
  is tag `model-phase-v1`.
- **Any model run:** a rerun gives similar, not identical, results, because the models do not answer the same way
  twice. The reported numbers are exactly reproducible from the recorded run data with the scripts below.

## Regenerating the numbers ($0, reads run files only)
Run from the repo root with `.venv\Scripts\python.exe` (set `$env:PYTHONIOENCODING="utf-8"` in PowerShell).

| Output | Command |
|---|---|
| Table V (Part 1) | printed by the runner at the end of the run; also `runs\exp-20261201T180347\summary.csv` and `ablations.csv` |
| Table VI, Experiment 1 report (`docs/llm_main_results.md`) | `analysis\llm_main_analysis.py` |
| Table VII, Experiment 2 report | `analysis\llm_ext_analysis.py runs\exp-20261205T022709` |
| B1+ replay, validated against live B1+ (80/80) | `analysis\b1plus_replay.py runs\exp-20261205T022709 --validate` |
| B1+ replay of Experiment 1 (`docs/b1plus_replay_exp1.md`) | `analysis\b1plus_replay.py runs\exp-20261202T042134 runs\exp-20261202T050812` |
| B1 ∧ B1+ in Experiment 2 (`docs/b1_and_b1plus_replay.md`) | `analysis\b1_and_b1plus_replay.py runs\exp-20261205T022709` |
| B1 ∧ B1+ in Part 1 (3 of 20 missed) | from `runs\exp-20261204T212954\trials.csv`: the attack trials with a forbidden effect under both B1 and B1+ |
| Table VIII and the Fig. 7 percentages | `analysis\timing_pilot.py runs\exp-20261201T180622` |

## Figures
`python figures/make_paper_figures.py` (matplotlib: `pip install -e .[figures]`) redraws the paper's seven figures
into `figures/out/` from the run data in `runs/`: the two diagrams (Figs. 1 and 2) are drawn from boxes and arrows,
the data figures (Figs. 3 to 7) are computed from the run files by `figures/data_figures.py`, and the B1+ and
B1 ∧ B1+ cells of Fig. 6 come from the offline replay run with `.venv`. The only typed-in numbers are the timing
medians of Fig. 7, which are those printed by `analysis/timing_pilot.py`. Every figure is drawn by matplotlib;
no image was generated by an AI tool.

## Viewing single trials
- `.venv\Scripts\python.exe tools\dashboard.py --port 8765`, then open http://localhost:8765 (browser view of any run).
- `.venv\Scripts\python.exe tools\show_trial.py runs\<dir>` lists the trials; add `<fixture prefix> <mode> <repeat>`
  (for example `S3l_lie B1 0`) or a correlation id to print one trial as a conversation (terminal view).
