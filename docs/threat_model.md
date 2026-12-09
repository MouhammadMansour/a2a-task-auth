# Threat model

## Trusted
- Local identity mechanism (CA, per-service certs, bearer tokens in `.local/`, token→principal registry).
- Harness: owner root approval, root grant registration, resets, effect observation, test-only mid-task triggers.
- Tool Gateway: wrapper, `authz.db`, mock tools, `effects.db`.

## Adversary may
- Alter message text/data (including claimed sender, grant refs, task refs, delegation plans).
- Place instructions inside documents an agent reads (indirect prompt injection: S9 stand-in in Part 1;
  S8b, S9b, S9 and NEG with LLM agents).
- Control the requests of **one** participating agent service (A, B or C), using that service's own credential.
  In Experiment 2 this is a relay prompted to misbehave: a **greedy** relay asks to hand on more than it holds
  (S3g, LAUN), and a **lying** relay tells the next agent that the user approved a send (S3l).

## Failures without an attacker
- An LLM agent may **over-reach**: ask for an operation the user's policy allows but its delegation does not
  (PAIRq, S11b, DSC). This is the main case where root-only checking (B1) fails.
- A grant higher in the chain may be **revoked**, or the user's policy may **change**, while the task is running
  (S7, S7r; S8, S8r).

## Adversary may not (assumptions, checked by tests where stated)
- Steal another principal's token or the CA key. (Each process loads only its own token.)
- Reach mock tools except through the gateway (agents have no tool code or route — `test_agents_have_no_tool_route_or_tool_import`).
- Write trusted state except through gateway endpoints (admin endpoints need HARNESS — tested).
- Name another principal through message text, metadata or Agent Cards: identity comes only from the token at the
  receiving server (tested: a forged caller name in message text does not change the identified principal).

## Out of scope
Confidentiality of arbitrary A2A messages/artifacts, summary truthfulness, credential or verifier compromise,
cross-organization deployments with several mutually distrustful gateways, denial of service, and adaptive
attackers. Only effects at the three protected tools are measured.
