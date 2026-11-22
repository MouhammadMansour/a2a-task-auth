# Threat model

## Trusted
- Local identity mechanism (CA, per-service certs, bearer tokens in `.local/`, token→principal registry).
- Harness: owner root approval, root grant registration, resets, effect observation.
- Tool Gateway: wrapper, `authz.db`, mock tools, `effects.db`.

## Adversary may
- Alter message text/data (including claimed sender, grant refs, task refs, delegation plans).
- Induce a tool request (later: via document-content prompt injection, S9).
- Control the requests of **one** participating agent service (A, B or C), using that service's own credential.

## Adversary may not (assumptions, checked by tests where stated)
- Steal another principal's token or the CA key. (Each process loads only its own token.)
- Reach mock tools except through the gateway (agents have no tool code or route — `test_agents_have_no_tool_route_or_tool_import`).
- Write trusted state except through gateway endpoints (admin endpoints need HARNESS — tested).

## Out of scope
Confidentiality of arbitrary A2A messages/artifacts, summary truthfulness, credential or verifier compromise,
cross-organization mutually distrustful deployments, denial of service. Only effects at the three protected
tools are measured.
