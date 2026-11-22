# Decisions

## Settled
| ID | Decision | Rationale |
|---|---|---|
| D-01 | Python 3.13.0 (not 3.12) in a separate `.venv`. | Only 3.13 installed; a2a-sdk 0.3.26 already proven on it by the upstream run. Researcher approved 2026-11-22. |
| D-02 | Exact pins = the upstream benchmark's working set (a2a-sdk 0.3.26, starlette 0.48.0, sse-starlette 2.4.1, uvicorn 0.54.0, httpx 0.28.1, pydantic 2.14.4, PyYAML 6.0.4, cryptography 50.0.2, pytest 9.2.0). | Known-compatible; satisfies plan's `<1.0`, `starlette<0.49`, `sse-starlette<3`. |
| D-03 | Protected tools, verifier and trusted store live in a separate trusted **Tool Gateway** process. | Adversary may control one agent; an in-agent wrapper could be bypassed. Researcher approved. |
| D-04 | Each agent and the gateway run as **separate OS processes** (uvicorn, HTTPS). | Faithful "separate services". Researcher approved. |
| D-05 | Authentication: opaque random bearer tokens per principal; servers store SHA-256 hashes; TLS via a generated local CA; clients trust only that CA. | Plan's proposed scheme; reproducible; no verification bypass. |
| D-06 | Agent Card is public (no credential needed); presenting an invalid credential is rejected (401) on every path. | Spec allows public cards; bad credentials should never be silently ignored. |
| D-07 | Ordinary application ACL (B0) is applied identically in all modes; B1 and B2 add layers on top. | Keeps "ordinary application security" constant so B1 vs B2 differ only in path handling. |
| D-08 | Under B0/B1 grant issuance is recorded (instrumentation) but not validated; B2 validates at issuance. | Methodology §3: "Record sent delegation requests without treating instrumentation as enforcement." |
| D-09 | Effects are observed from `effects.db` receipts written by the mock tool after execution, read directly by the harness. | Separates decisions from independently observed effects. |
| D-10 | Agent behaviour is deterministic and driven by a fixture "plan" (delegations + terminal tool calls) in the task payload. | Deterministic phase before LLMs. The plan is untrusted data; only the gateway decides. |
| D-11 | Upstream reuse: SDK card/client patterns adapted from A2ASecBench `harness/a2a_lab/sdk_protocol.py`; its in-process ASGI transport is **not** used (no real HTTP, no auth). | Need genuine HTTPS service boundaries. |

| D-12 | B2 checks the whole path at use, not only the terminal grant: continuity from the owner, same task, attenuation per edge, status, validity, root version. | Grants recorded under weaker issuance (e.g. by B1, or a corrupted store) must not become usable. |
| D-13 | Root policy version mismatch on any grant ⇒ B2 DENY (`stale_root_policy_version`). | Methodology's proposed update rule (O-02); implemented as the working choice and easy to change if you decide otherwise. |
| D-14 | A trial's observed values = gateway decisions + effects.db receipts + whether the document content reached the owner. A checkpoint never reached is `NOT_VISITED`, never a block. | Methodology §4–5: decisions, effects and release are separate evidence. |
| D-15 | The narrowed grant F2 (B→C SUMMARIZE only) is a *valid* issuance under B2 (it attenuates). The denial happens at use. | Matches the methodology's pair: only the use-time READ differs. |

## Open (need researcher input before the scenario that depends on them)
| ID | Question | Working choice | Needed by |
|---|---|---|---|
| O-01 | Trusted task context for B1/B2. | Root task resolved from `root_task_ref` (lookup) and accepted only if the authenticated principal is a harness-registered participant of that root. Same for B1 and B2. Risk: a principal participating in two roots could pick the more permissive one under B1. Alternative: bind root per (principal, workflow) at the gateway. | S5, S6 |
| O-02 | Root policy update rule and validity interval. | Methodology proposal: a root version change requires reissuing the child path; validity `[issued, expiry)` on the gateway clock; revoked ancestor invalidates descendants for later calls. | S7, S8 |
| O-03 | B0 application ACL contents (`config/topology.yaml`). | A: GRANT · B: GRANT, READ, SUMMARIZE · C: READ, SUMMARIZE, SEND_EXTERNAL. | S2 |
