# Related-work feature matrix (2026-12-06)

Desk work, no runs. Planned in `extension_plan.md` §7; asked for again in the final peer review.

**Sources:** each cell was checked against the source itself on 2026-12-06:
- RFC 8693 text;
- the Macaroons paper PDF;
- the UCAN delegation, invocation and revocation specs;
- the IETF draft -03 (Sections 1–5 read verbatim, Sections 6–12 through a fetched summary, marked ‡);
- the Progent, CaMeL and Multi-CaMeL arXiv pages (abstract plus HTML);
- A2ASecBench and AgentDojo from the methodology's checked references.

**Two tables, following the citation rule D-49:**
- Table 1 is the formal comparison: peer-reviewed papers, standards, and the references already in the methodology.
- Table 2 is design context only. It lists community specifications, Internet-Drafts and preprints, which are read
  for ideas and never used as evidence.

**Legend:**
- ✔ supported
- ~ partly or indirectly (see the note)
- ✖ not supported
- — not applicable (a benchmark, not an authorization mechanism)

**Columns:**
1. **Narrows:** authority can only shrink at each hand-off.
2. **Path check:** the enforcement point checks the whole delegation path, not only the presented credential.
3. **Upstream revocation:** revoking an earlier link blocks later use downstream.
4. **Holder:** a credential can't be used by someone it wasn't issued to.
5. **Task:** authority is bound to a task.
6. **Multi-agent / A2A:** designed for agents that delegate to agents.
7. **LLM agents:** evaluated with real LLM agents.
8. **Compares guards:** measures what weaker checks (root-only, local) let through.

## Table 1: formal comparison

| System | 1 Narrows | 2 Path check | 3 Upstream revocation | 4 Holder | 5 Task | 6 Multi-agent / A2A | 7 LLM agents | 8 Compares guards |
|---|---|---|---|---|---|---|---|---|
| **This work (B2)** | ✔ at issuance | ✔ at every use | ✔ (S7r live; S7 scripted) | ✔ token identity at the receiving server | ✔ root task bound to the caller | ✔ official A2A SDK, separate HTTPS agents | ✔ Gemini 3.8 Flash, Qwen3 8B | ✔ B0 / B1 / B1+ / B1 ∧ B1+ / B2 |
| Macaroons (NDSS 2014) | ✔ caveats attenuate | ✔ target verifies the nested HMAC chain | ~ short lifetimes, freshness caveats, third-party revocation-check caveats | ~ bearer credentials; holder-of-key proofs via third-party caveats | ~ contextual caveats ("for what purpose") | ✖ cloud services | ✖ | ✖ |
| OAuth 2.0 Token Exchange (RFC 8693) | ~ the server may issue a narrower token; no subset rule | ✖ prior actors in nested `act` are "informational only" (§4.1) | ✖ revocation propagation is "not a general property" (§2.1) | ~ current actor identified (`act`) | ✖ | ✖ services | ✖ | ✖ |
| Progent | ~ task-specific policy; updates judged narrowing vs. expansion | ✖ no delegation chain | ✖ | — | ✔ policy generated from the user's task | ~ supports multi-agent systems (AutoGen sub-agents), no chain | ✔ AgentDojo, ASB | ✖ (with/without the defense) |
| CaMeL | ✖ capabilities on data values, not delegated authority | ✖ | ✖ | — | ~ control flow from the trusted user query | ✖ single agent | ✔ AgentDojo | ✖ |
| A2ASecBench (ICLR 2026) | — | — | — | — | — | ✔ A2A, one hop | ✔ Gemini 2.5 Flash | ✖ (attack benchmark) |
| AgentDojo (NeurIPS 2024) | — | — | — | — | — | ✖ single agent | ✔ | ✖ (attack/utility benchmark) |

## Table 2: design context (D-49; not evidence)

| System | 1 Narrows | 2 Path check | 3 Upstream revocation | 4 Holder | 5 Task | 6 Multi-agent / A2A | 7 LLM agents | 8 Compares guards |
|---|---|---|---|---|---|---|---|---|
| UCAN v1.0 (community spec) | ✔ "restate or attenuate" | ✔ the whole proof chain travels with the invocation and is validated before execution | ~ a revoked proof is ignored in chains that contain it; spread by cache/gossip; "last resort" | ✔ `aud` of each proof = `iss` of the next | ~ invocation Task ID (CID) | ~ generic agents; not AI | ✖ | ✖ |
| IETF draft-asor-wimse-agent-delegation-chain-03 (individual draft, 2026-10-27) | ✔ "MUST be a subset" per hop | ✔ offline at the verifier | ~ expiry; optional status list; cascade "by local policy" ‡ | ✔ holder binding needs the request ‡ | not verified | ✔ AI agent chains (not A2A specifically) | ✖ | ✖ (conformance test vectors only ‡) |
| Multi-CaMeL, "Can CaMeLs Talk?" (arXiv 2610.05640, **preprint**) | ✖ provenance, not authority | ~ provenance carried across agent boundaries | ✖ | — | ~ trusted instructions vs. untrusted data | ✔ multi-agent, own protocol (not A2A) | ✔ MultiAgentDojo, AssetOpsBench | ✖ |

## What the matrix shows
- **The mechanism is not new.** Macaroons (narrowing plus chain verification) and the newer designs (UCAN, the IETF
  draft) already specify narrowing at each hop and checking the full chain. The IETF draft targets AI-agent chains
  directly.
- **What none of the listed works does:**
  - put task-bound, chain-aware checking at an **A2A tool gateway** with authenticated, separate agents;
  - **measure it with real LLM agents** against weaker guards (root-only, caller-only, both combined), with
    hand-written ground truth and receipts.
- **Agent-security systems** (Progent, CaMeL, Multi-CaMeL) secure a single agent's tool calls or the provenance of
  data, not authority delegated between agents.
- **RFC 8693** explicitly ignores prior actors in access-control decisions, which is the root/local-check pattern
  this study measures.
- **So the claim stands as written:** an A2A application and empirical characterization, not a new authorization
  principle.

## Correction found while checking
- The citation rule D-49 and `extension_plan.md` §7 list "Multi-CaMeL NeurIPS 2026" as peer-reviewed.
- The arXiv page (v1, submitted 2026-10-05) marks it as a **preprint**, with no venue.
- Under D-49 it therefore belongs in Table 2 (ideas only), as placed here.
