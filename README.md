# a2a-task-auth-research

Testbed for **Runtime Task-Scoped Authorization Verification for Secure Multi-Hop Delegation in A2A Systems**.
Three deterministic A2A agents (A → B → C) run as separate HTTPS services using the official `a2a-sdk` 0.3.26.
All protected document operations go through a trusted Tool Gateway that applies B0 / B1 / B2 authorization and
records independently observed effects.

## Quick start (Windows PowerShell, verified)
```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -m a2a_task_auth.harness.setup_local   # local CA + tokens into .local\
.venv\Scripts\python.exe -m pytest -q                           # 52 passed
.venv\Scripts\python.exe -m a2a_task_auth.harness.demo          # benign A->B->C run with trace
.venv\Scripts\python.exe -m a2a_task_auth.harness.experiment    # all scenario fixtures under B0, B1, B2
```

Docs: `docs/architecture.md`, `docs/threat_model.md`, `docs/decisions.md`, `docs/implementation_status.md`,
`docs/reproducibility.md`. Authoritative methodology: `docs/methodology/`.
