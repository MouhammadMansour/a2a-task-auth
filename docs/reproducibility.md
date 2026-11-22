# Reproducibility

## Tested environment
- Windows 11 Home 10.0.26300, PowerShell, Git 2.47.1, OpenSSL 3.2.3
- Python 3.13.0 (`py -3.13`)
- Packages (exact): a2a-sdk 0.3.26, starlette 0.48.0, sse-starlette 2.4.1, uvicorn 0.54.0, httpx 0.28.1,
  httpx-sse 0.4.3, pydantic 2.14.4, PyYAML 6.0.4, cryptography 50.0.2, pytest 9.2.0 (fastapi 0.163.2 and
  protobuf 7.36.2 arrive transitively)
- A2A protocol 0.3.0, JSON-RPC binding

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
.venv\Scripts\python.exe -m a2a_task_auth.harness.setup_local
```

## Run
```powershell
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m a2a_task_auth.harness.demo
```
Demo output lands in `runs\demo-<timestamp>\` (trace JSONL, authz.db, effects.db, process logs).
Regenerate secrets with `setup_local --force`.
