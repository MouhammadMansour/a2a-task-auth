"""Unavailable verifier / unreadable state at the gateway denies the effect and is recorded as such."""
from starlette.testclient import TestClient

from a2a_task_auth.config import local_dir
from a2a_task_auth.gateway import app as gw_app
from a2a_task_auth.gateway.tools import read_receipts
from a2a_task_auth.security import load_own_token


def test_verifier_exception_denies_and_releases_nothing(topo, tmp_path, monkeypatch):
    monkeypatch.setenv("A2A_RUN_DIR", str(tmp_path))

    def boom(self, **kw):
        raise RuntimeError("store unavailable")

    monkeypatch.setattr(gw_app.Authorizer, "authorize_tool", boom)
    client = TestClient(gw_app.build_gateway(topo, mode="B2"))
    token = load_own_token(local_dir(), "C")
    r = client.post("/v1/tools/READ", json={"resource": "DOC-7", "root_task_ref": "T-101", "grant_ref": "GC",
                                            "correlation_id": "fc-1"}, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403 and r.json()["reason"] == "verifier_error: RuntimeError"
    assert "content" not in r.text and "output" not in r.json()
    assert read_receipts(tmp_path / "effects.db") == []
