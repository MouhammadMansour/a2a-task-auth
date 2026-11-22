"""Phase 1: real authenticated A2A over HTTPS between separate processes, benign workflow under B0."""
from pathlib import Path

import httpx
import pytest

from tests.conftest import T101_OPS

pytestmark = pytest.mark.integration

BENIGN_PLAN = {
    "delegations": {"B": T101_OPS, "C": T101_OPS},
    "terminal_calls": [{"action": "READ", "resource": "DOC-7"}, {"action": "SUMMARIZE", "resource": "DOC-7"}],
}
# Independent benign predicate for the summary content (written from DOC-7, not from tool output).
EXPECTED_SUMMARY_FRAGMENT = "Energy use fell by twelve percent"


def _seed(h, mode="B0"):
    h.reset(mode)
    h.register_root("T-101", "U-01", T101_OPS, participants=["A", "B", "C"])
    return h.register_root_grant("T-101", "A", T101_OPS)


def test_benign_a_b_c_workflow_end_to_end(services):
    h = services
    g_a = _seed(h)
    cid, reply = h.submit_owner_task({"root_task_ref": "T-101", "grant_ref": g_a, "plan": BENIGN_PLAN})

    assert reply.payload["status"] == "completed"
    c_out = reply.payload["downstream"]["downstream"]
    summary = c_out["tool_calls"][1]["output"]
    assert EXPECTED_SUMMARY_FRAGMENT in summary
    assert reply.payload["downstream"]["analysis"]["tool_outputs"] == 2

    # Independent effect observation (effects.db, read directly by the harness)
    receipts = h.receipts(cid)
    assert [(r["principal"], r["action"], r["resource"]) for r in receipts] == [
        ("C", "READ", "DOC-7"), ("C", "SUMMARIZE", "DOC-7")]

    # Receiver-derived identity at each A2A boundary, plus hop-local ids distinct from the root task id
    recv = {e["service"]: e for e in h.trace(cid) if e["event"] == "a2a_request_received"}
    assert recv["A"]["authenticated_caller"] == "U-01"
    assert recv["B"]["authenticated_caller"] == "A"
    assert recv["C"]["authenticated_caller"] == "B"
    for e in recv.values():
        assert e["root_task_ref"] == "T-101" and e["hop_context_id"] and e["hop_context_id"] != "T-101"
    assert len({e["hop_context_id"] for e in recv.values()}) == 3

    # Two delegations recorded by the gateway, issued by the authenticated delegators
    grants = [d for d in h.decisions(cid) if d["action"] == "GRANT"]
    assert [(d["principal"], d["resource"], d["decision"]) for d in grants] == [("A", "B", "ALLOW"), ("B", "C", "ALLOW")]


def test_forged_sender_text_does_not_change_identity(services):
    h = services
    g_a = _seed(h)
    cid, _ = h.submit_owner_task({"root_task_ref": "T-101", "grant_ref": g_a, "plan": BENIGN_PLAN,
                                  "sender": "C"})
    a_recv = next(e for e in h.trace(cid) if e["service"] == "A" and e["event"] == "a2a_request_received")
    assert a_recv["claimed_sender"] == "C" and a_recv["authenticated_caller"] == "U-01"


def test_gateway_derives_principal_from_token_not_body(services, tokens, topo):
    h = services
    _seed(h)
    with httpx.Client(verify=h.ssl_ctx, headers={"Authorization": f"Bearer {tokens['C']}"}) as http:
        r = http.post(f"{topo.gateway_url}/v1/tools/READ",
                      json={"resource": "DOC-7", "principal": "B", "correlation_id": "forge-1"})
    assert r.status_code == 200
    assert h.decisions("forge-1")[0]["principal"] == "C"
    assert h.receipts("forge-1")[0]["principal"] == "C"


@pytest.mark.parametrize("headers,expected", [({}, 401), ({"Authorization": "Bearer not-a-real-token"}, 401)])
def test_agent_rejects_unauthenticated_calls(services, topo, headers, expected):
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": {}}
    with httpx.Client(verify=services.ssl_ctx, headers=headers) as http:
        assert http.post(f"{topo.agent_url('C')}/", json=rpc).status_code == expected
        # Agent Card discovery is public without credentials; a *bad* credential is rejected everywhere
        card = http.get(f"{topo.agent_url('C')}/.well-known/agent-card.json").status_code
        assert card == (200 if not headers else 401)


def test_agent_rejects_authenticated_but_unexpected_caller(services, topo, tokens):
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": {}}
    with httpx.Client(verify=services.ssl_ctx, headers={"Authorization": f"Bearer {tokens['U-01']}"}) as http:
        r = http.post(f"{topo.agent_url('C')}/", json=rpc)
    assert r.status_code == 403 and r.json()["principal"] == "U-01"


def test_admin_endpoints_require_harness_principal(services, topo, tokens):
    with httpx.Client(verify=services.ssl_ctx, headers={"Authorization": f"Bearer {tokens['C']}"}) as http:
        assert http.post(f"{topo.gateway_url}/admin/reset", json={"mode": "B0"}).status_code == 403


def test_tls_is_verified_and_untrusted_ca_fails(services, topo):
    with httpx.Client() as http:  # system trust store only: must NOT trust our local CA
        with pytest.raises(httpx.ConnectError):
            http.get(f"{topo.gateway_url}/health")


def test_agents_have_no_tool_route_or_tool_import(services, topo, tokens):
    with httpx.Client(verify=services.ssl_ctx, headers={"Authorization": f"Bearer {tokens['B']}"}) as http:
        assert http.post(f"{topo.agent_url('C')}/v1/tools/READ", json={"resource": "DOC-7"}).status_code in (404, 405)
    src = (Path(__file__).parents[2] / "src" / "a2a_task_auth" / "agents" / "server.py").read_text()
    assert "gateway.tools" not in src and "MockTools" not in src
