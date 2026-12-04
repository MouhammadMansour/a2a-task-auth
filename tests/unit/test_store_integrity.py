"""Code review fixes F1, F3, F4: immutable policy versions, all-or-nothing state changes, atomic effects."""
import sqlite3

import pytest
from starlette.testclient import TestClient

from a2a_task_auth.config import local_dir
from a2a_task_auth.gateway import app as gw_app
from a2a_task_auth.gateway.authz import Authorizer
from a2a_task_auth.gateway.store import AuthzStore, Grant, Op, PolicyConflict, Root
from a2a_task_auth.gateway.tools import MockTools, read_receipts
from a2a_task_auth.security import load_own_token

NOW = 1_000_000.0
READ, SUM = Op("READ", "DOC-7"), Op("SUMMARIZE", "DOC-7")


def root(version, at=NOW - 100):
    return Root("T-101", "U-01", "active", version, at, NOW + 1000)


# ---------------------------------------------------------------- F1: policy versions are immutable
def test_same_version_with_other_operations_is_refused_and_old_operations_stay(tmp_path):
    s = AuthzStore(tmp_path / "a.db")
    s.put_root(root(1), [READ, SUM], ["A"])
    with pytest.raises(PolicyConflict):
        s.put_root(root(1), [SUM], ["A"])  # attempt to drop READ under the same version
    assert s.root_ops("T-101", 1) == frozenset({READ, SUM})


def test_same_version_identical_retry_is_accepted(tmp_path):
    s = AuthzStore(tmp_path / "a.db")
    s.put_root(root(1), [READ, SUM], ["A"])
    s.put_root(root(1), [SUM, READ], ["A", "B"])  # same set, extra participant
    assert s.root_ops("T-101", 1) == frozenset({READ, SUM}) and s.bound_root("B") == "T-101"


def test_older_version_is_refused_and_newer_version_replaces(tmp_path):
    s = AuthzStore(tmp_path / "a.db")
    s.put_root(root(1), [READ, SUM], ["A"])
    s.put_root(root(2), [SUM], ["A"])
    assert s.get_root("T-101").policy_version == 2 and s.root_ops("T-101", 2) == frozenset({SUM})
    with pytest.raises(PolicyConflict):
        s.put_root(root(1), [READ, SUM], ["A"])
    assert s.get_root("T-101").policy_version == 2


def test_narrowed_policy_version_denies_read_in_b2(tmp_path):
    """The reviewer's scenario: READ removed from the policy must not stay authorized."""
    s = AuthzStore(tmp_path / "a.db")
    s.put_root(root(1), [READ, SUM], ["A", "B", "C"])
    s.put_root(root(2), [SUM], ["A", "B", "C"])
    s.put_grant(Grant("GA", "T-101", None, "U-01", "A", "active", NOW - 10, NOW + 500, None, 2), [SUM])
    d = Authorizer(s, {"A": frozenset({"READ", "SUMMARIZE", "GRANT"})}, "B1").authorize_tool(
        principal="A", root_task_ref="T-101", grant_ref="GA", op=READ, now=NOW)
    assert not d.allow


# ---------------------------------------------------------------- F3: all-or-nothing state changes
def test_failed_grant_insert_leaves_no_partial_grant(tmp_path):
    s = AuthzStore(tmp_path / "a.db")
    s.put_root(root(1), [READ, SUM], ["A"])
    s.put_grant(Grant("G1", "T-101", None, "U-01", "A", "active", NOW, NOW + 1, None, 1), [READ])
    with pytest.raises(sqlite3.IntegrityError):  # duplicate id fails on the grants row, after nothing else
        s.put_grant(Grant("G1", "T-101", None, "U-01", "A", "active", NOW, NOW + 1, None, 1), [SUM])
    assert s.grant_ops("G1") == frozenset({READ})


def test_failure_inside_nested_block_rolls_back_the_outer_block(tmp_path):
    s = AuthzStore(tmp_path / "a.db")
    s.put_root(root(1), [READ], ["A"])
    with pytest.raises(RuntimeError):
        with s.tx():
            s.put_grant(Grant("G2", "T-101", None, "U-01", "A", "active", NOW, NOW + 1, None, 1), [READ])
            raise RuntimeError("crash after the grant, before its decision record")
    assert s.get_grant("G2") is None and s.grant_ops("G2") == frozenset()


def _client(topo, tmp_path, monkeypatch):
    monkeypatch.setenv("A2A_RUN_DIR", str(tmp_path))
    client = TestClient(gw_app.build_gateway(topo, mode="B0"))
    return client, load_own_token(local_dir(), "A")


def test_grant_store_failure_issues_nothing_and_answers_503(topo, tmp_path, monkeypatch):
    def boom(self, g, ops):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(gw_app.AuthzStore, "put_grant", boom)
    client, token = _client(topo, tmp_path, monkeypatch)
    r = client.post("/v1/grants", json={"delegate": "B", "operations": [{"action": "READ", "resource": "DOC-7"}],
                                        "correlation_id": "f3-1"}, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 503 and r.json()["reason"] == "store_error: OperationalError"
    assert "grant_id" not in r.json()


def test_unrecordable_tool_decision_is_not_executed(topo, tmp_path, monkeypatch):
    def boom(self, **kw):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(gw_app.AuthzStore, "record_decision", boom)
    client, token = _client(topo, tmp_path, monkeypatch)
    r = client.post("/v1/tools/READ", json={"resource": "DOC-7", "correlation_id": "f3-2"},
                    headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 503 and "output" not in r.json()
    assert read_receipts(tmp_path / "effects.db") == []


# ---------------------------------------------------------------- F4: receipt and delivery are atomic
def test_failed_delivery_leaves_no_receipt(tmp_path, monkeypatch):
    tools = MockTools(tmp_path / "effects.db")

    def boom(self, effect_id, destination, body):
        raise sqlite3.OperationalError("disk full")
    monkeypatch.setattr(MockTools, "_deliver", boom)
    with pytest.raises(sqlite3.OperationalError):
        tools.execute(action="SEND_EXTERNAL", resource="DOC-7", destination="partner@mock.invalid",
                      principal="C", correlation_id="f4", decision_seq=1)
    assert read_receipts(tmp_path / "effects.db") == []
    assert tools.db.execute("SELECT COUNT(*) FROM mock_outbox").fetchone()[0] == 0
    # the connection is usable again afterwards
    out = tools.execute(action="SUMMARIZE", resource="DOC-7", destination="", principal="C",
                        correlation_id="f4", decision_seq=2)
    assert out["effect_id"] == 1
