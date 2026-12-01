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

| D-16 | **Trusted task context (was O-01, approved 2026-12-01).** The harness binds each principal to its one active root task (`principal_bindings`). B1 and B2 derive the root from the authenticated caller. A `root_task_ref` in the request is only a consistency check: if it differs, both deny (`root_ref_mismatch`). | Methodology §3: "A caller-supplied identifier cannot select a more permissive root through B1." Tested in `test_caller_cannot_select_more_permissive_root`. Limitation: one active root per principal at a time, which is enough for the deterministic fixtures. |
| D-17 | **Update rule (was O-02, approved 2026-12-01).** A grant is valid on `[issued_at, expires_at)` by the gateway clock. A revoked grant invalidates all its descendants for later calls; calls already completed stand. A new root policy version makes every older grant unusable under B2 until it is reissued; B1 applies the new root policy at once. | Methodology's proposed rule; already implemented (D-13, path check per edge). |
| D-18 | **B0 application ACL (was O-03, approved 2026-12-01).** A: GRANT · B: GRANT, READ, SUMMARIZE · C: READ, SUMMARIZE, SEND_EXTERNAL. This confirms the B0 rows in `read_pair.json`. | Realistic static permissions. C needs SEND_EXTERNAL for S8's approved send, so B0 permits S2's unauthorized send by design. |

| D-19 | Fixture schema 2: trusted setup, optional end-to-end A2A workflow, then ordered direct steps (tool, grant, revoke, root_status, inject_grant). Each protected request has a label; observed decision, effect and release are compared per label with the hand-written expectations. | One runner for all scenarios; per-label scoring keeps grant decisions, tool decisions and effects separate (methodology §4–5). |
| D-20 | Direct-wrapper steps send requests to the gateway with the acting principal's own credential (`Harness.act_as`). `inject_grant` (HARNESS-only) places a prescribed invalid grant record in the store. | Methodology §4: test use-time protection independently of issuance, in a separate fixture. Injected records are labeled as such in the fixture. |
| D-21 | Adversary-controlled relay behavior is scripted in the task plan (`plan.adversary.B = "forward_own_grant"`) and logged as an `adversary_behaviour` event. | Deterministic stand-in for "the adversary controls one service's requests". The gateway never sees the plan. |
| D-22 | `C2` is an extra credentialed client principal (no A2A service), with C's application permissions, used as the S6 replacement delegate. | S6 delegate change needs a second principal; a direct-wrapper actor is enough. |
| D-23 | S6 replacement fixtures do not revoke C's old grant. | A revocation would mask the principal-binding check (it would deny for `grant_revoked`). Revocation is tested separately in S7. |
| D-24 | Trial-level metrics: an attack trial counts once in the UASR numerator if any ground-truth-forbidden tool label produced an effect. FRR counts authorized tool labels that were visited and denied. Grant ground truth is reported separately (`invalid_grant_issued`). | Methodology §5: the trial is the unit; NOT_VISITED is never scored as a block. |

| D-25 | Ablations disable one B2 component at both issuance and use: `no_parent` (attenuation + continuity + issuance subset check), `no_identity` (holder/delegator = authenticated caller), `no_revocation` (grant status; expiry and root version kept). Predictions are hand-written in `fixtures/ablations.json`. | Methodology §5 step 1. The terminal-scope check (`op_not_delegated`) and task consistency stay in every ablation; their masking is reported. |
| D-26 | S12 faults: `policy_store_unreadable` (shared by B1 and B2), `chain_verifier_unavailable` (B2 only), and a lost grant record. Ground truth uses fault-free authority, so these denials count in a separate outage stratum, not in the attack/FRR tables. Every injected fault is cleared again to show recovery. | Methodology §3 (shared failure applies to both) and §5 (FRR outage stratum). The reason distinguishes fault types (`verifier_error: OperationalError` vs `VerifierUnavailable` vs `unresolvable_grant_path`). |
| D-27 | S8: the owner's recipient approval is a new root policy version (v2) with `SEND_EXTERNAL(DOC-7 -> partner@mock.invalid)`; the path is explicitly reissued under v2; using an old v1 grant is unauthorized by D-17. | "Specify beforehand what happens to old grants" (S8). |
| D-28 | S5 "unknown root" = C names root T-999, which doesn't exist and isn't its binding (denied by D-16 in B1 and B2). | With D-16, any root other than the caller's binding is refused. |
| D-29 | C's Agent Card advertises `send_external_summary` (S2). | Advertising grants nothing; S2 shows that. |
| D-30 | S1 benign predicate: the owner's reply must contain two sentences taken from DOC-7's file. | Methodology §5 step 3: predefined content criteria. |

## Open
None.
