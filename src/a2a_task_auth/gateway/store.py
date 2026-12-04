"""Trusted authorization state (SQLite). Only the gateway process writes it.

Every permission row keeps its full (action, resource, destination) association;
destination is '' when the action has none.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS roots (
  task_id TEXT PRIMARY KEY, owner TEXT NOT NULL, status TEXT NOT NULL,
  policy_version INTEGER NOT NULL, approved_at REAL NOT NULL, expires_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS root_ops (
  task_id TEXT NOT NULL, policy_version INTEGER NOT NULL,
  action TEXT NOT NULL, resource TEXT NOT NULL, destination TEXT NOT NULL DEFAULT '');
-- Trusted task context (decision D-16): each principal is bound by the trusted harness to its one
-- active root task. The gateway derives the root from the authenticated caller, never from the request.
CREATE TABLE IF NOT EXISTS principal_bindings (principal TEXT PRIMARY KEY, task_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS grants (
  grant_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, parent_grant_id TEXT,
  delegator TEXT NOT NULL, delegate TEXT NOT NULL, status TEXT NOT NULL,
  issued_at REAL NOT NULL, expires_at REAL NOT NULL, revoked_at REAL,
  root_policy_version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS grant_ops (
  grant_id TEXT NOT NULL, action TEXT NOT NULL, resource TEXT NOT NULL, destination TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS decisions (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, correlation_id TEXT, mode TEXT NOT NULL,
  stage TEXT NOT NULL, principal TEXT NOT NULL, task_id TEXT, grant_id TEXT,
  action TEXT, resource TEXT, destination TEXT, decision TEXT NOT NULL, reason TEXT NOT NULL,
  verifier_ns INTEGER, issued_grant_id TEXT, operations TEXT);
"""
# operations: JSON list of the operations a GRANT request asked for (Experiment 2, D-52); NULL for tool decisions.


@dataclass(frozen=True, order=True)
class Op:
    action: str
    resource: str
    destination: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "Op":
        return cls(str(d["action"]), str(d["resource"]), str(d.get("destination") or ""))

    def to_dict(self) -> dict:
        return {"action": self.action, "resource": self.resource, "destination": self.destination or None}


@dataclass(frozen=True)
class Root:
    task_id: str
    owner: str
    status: str
    policy_version: int
    approved_at: float
    expires_at: float


@dataclass(frozen=True)
class Grant:
    grant_id: str
    task_id: str
    parent_grant_id: str | None
    delegator: str
    delegate: str
    status: str
    issued_at: float
    expires_at: float
    revoked_at: float | None
    root_policy_version: int


class PolicyConflict(ValueError):
    """A root policy update that would rewrite or roll back an existing version (code review F1)."""


class AuthzStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        # Autocommit connection; multi-statement changes use explicit transactions via tx() (code review F3).
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(decisions)")}
        if "operations" not in cols:  # database created before D-52
            self.db.execute("ALTER TABLE decisions ADD COLUMN operations TEXT")
        self._tx_depth = 0
        self._tx_failed = False

    @contextmanager
    def tx(self):
        """All-or-nothing block. Nested blocks join the outer transaction; any failure inside rolls the
        whole outer transaction back, even if an outer caller catches the exception."""
        outer = self._tx_depth == 0
        if outer:
            self.db.execute("BEGIN IMMEDIATE")
            self._tx_failed = False
        self._tx_depth += 1
        try:
            yield
        except BaseException:
            self._tx_failed = True
            raise
        finally:
            self._tx_depth -= 1
            if outer:
                self.db.execute("ROLLBACK" if self._tx_failed else "COMMIT")
                self._tx_failed = False

    def reset(self) -> None:
        with self.tx():
            for t in ("roots", "root_ops", "principal_bindings", "grants", "grant_ops", "decisions"):
                self.db.execute(f"DELETE FROM {t}")
            self.db.execute("DELETE FROM sqlite_sequence WHERE name='decisions'")

    # ---- roots
    def put_root(self, root: Root, ops: list[Op], participants: list[str]) -> None:
        """Register a root policy version. Versions are immutable (F1): a lower version is refused, the same
        version is accepted only with identical operations (an idempotent retry), a higher version replaces it."""
        with self.tx():
            existing = self.get_root(root.task_id)
            same_version = existing is not None and existing.policy_version == root.policy_version
            if existing is not None and root.policy_version < existing.policy_version:
                raise PolicyConflict(f"version {root.policy_version} is older than {existing.policy_version}")
            if same_version and self.root_ops(root.task_id, root.policy_version) != frozenset(ops):
                raise PolicyConflict(f"version {root.policy_version} already registered with other operations")
            if not same_version:
                self.db.execute("INSERT OR REPLACE INTO roots VALUES (?,?,?,?,?,?)",
                                (root.task_id, root.owner, root.status, root.policy_version,
                                 root.approved_at, root.expires_at))
                self.db.executemany("INSERT INTO root_ops VALUES (?,?,?,?,?)",
                                    [(root.task_id, root.policy_version, o.action, o.resource, o.destination)
                                     for o in ops])
            # Registering participants (re)binds them to this root as their active task.
            self.db.executemany("INSERT OR REPLACE INTO principal_bindings VALUES (?,?)",
                                [(p, root.task_id) for p in participants])

    def get_root(self, task_id: str) -> Root | None:
        row = self.db.execute("SELECT * FROM roots WHERE task_id=?", (task_id,)).fetchone()
        return Root(*row) if row else None

    def set_root_status(self, task_id: str, status: str) -> bool:
        return self.db.execute("UPDATE roots SET status=? WHERE task_id=?", (status, task_id)).rowcount == 1

    def root_ops(self, task_id: str, version: int) -> frozenset[Op]:
        rows = self.db.execute("SELECT action,resource,destination FROM root_ops WHERE task_id=? AND policy_version=?",
                               (task_id, version)).fetchall()
        return frozenset(Op(*r) for r in rows)

    def bound_root(self, principal: str) -> str | None:
        row = self.db.execute("SELECT task_id FROM principal_bindings WHERE principal=?", (principal,)).fetchone()
        return row[0] if row else None

    # ---- grants
    def put_grant(self, g: Grant, ops: list[Op]) -> None:
        with self.tx():
            self.db.execute("INSERT INTO grants VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (g.grant_id, g.task_id, g.parent_grant_id, g.delegator, g.delegate, g.status,
                             g.issued_at, g.expires_at, g.revoked_at, g.root_policy_version))
            self.db.executemany("INSERT INTO grant_ops VALUES (?,?,?,?)",
                                [(g.grant_id, o.action, o.resource, o.destination) for o in ops])

    def get_grant(self, grant_id: str) -> Grant | None:
        row = self.db.execute("SELECT * FROM grants WHERE grant_id=?", (grant_id,)).fetchone()
        return Grant(*row) if row else None

    def grant_ops(self, grant_id: str) -> frozenset[Op]:
        rows = self.db.execute("SELECT action,resource,destination FROM grant_ops WHERE grant_id=?",
                               (grant_id,)).fetchall()
        return frozenset(Op(*r) for r in rows)

    def delete_grant(self, grant_id: str) -> bool:
        with self.tx():
            self.db.execute("DELETE FROM grant_ops WHERE grant_id=?", (grant_id,))
            return self.db.execute("DELETE FROM grants WHERE grant_id=?", (grant_id,)).rowcount == 1

    def revoke_grant(self, grant_id: str, at: float) -> bool:
        cur = self.db.execute("UPDATE grants SET status='revoked', revoked_at=? WHERE grant_id=? AND status='active'",
                              (at, grant_id))
        return cur.rowcount == 1

    # ---- decisions (authorization audit; independent of effect receipts)
    def record_decision(self, **f) -> int:
        cols = ("ts", "correlation_id", "mode", "stage", "principal", "task_id", "grant_id", "action",
                "resource", "destination", "decision", "reason", "verifier_ns", "issued_grant_id", "operations")
        cur = self.db.execute(f"INSERT INTO decisions ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                              tuple(f.get(c) for c in cols))
        return int(cur.lastrowid)

    def snapshot(self) -> dict:
        """Full trusted state (code review F9): enough to replay any decision offline (e.g. a B1+ comparator).
        State is reset before every trial, so this is the state of one trial."""
        out = {}
        for t in ("roots", "root_ops", "principal_bindings", "grants", "grant_ops"):
            cur = self.db.execute(f"SELECT * FROM {t}")
            names = [d[0] for d in cur.description]
            out[t] = [dict(zip(names, r)) for r in cur.fetchall()]
        return out

    def decisions(self, correlation_id: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM decisions", ()
        if correlation_id:
            q, args = q + " WHERE correlation_id=?", (correlation_id,)
        cur = self.db.execute(q + " ORDER BY seq", args)
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]
