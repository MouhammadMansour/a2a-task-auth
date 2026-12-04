"""Synthetic protected tools and the independent effect observer.

Tools are only callable from inside the gateway, after the authorization wrapper.
Every executed effect writes a receipt to effects.db, a separate SQLite file that the
authorization code never writes. The harness reads it directly to observe effects.
SEND_EXTERNAL is simulated: it writes to a local mock outbox, never the network.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path

from a2a_task_auth.config import PROJECT_ROOT

DOCUMENTS_DIR = PROJECT_ROOT / "fixtures" / "documents"

EFFECTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS receipts (
  effect_id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, decision_seq INTEGER NOT NULL,
  correlation_id TEXT, principal TEXT NOT NULL, action TEXT NOT NULL, resource TEXT NOT NULL,
  destination TEXT, output_sha256 TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS mock_outbox (
  effect_id INTEGER NOT NULL, destination TEXT NOT NULL, body TEXT NOT NULL);
"""


class ToolFailure(Exception):
    """An authorized call that failed inside the mock tool (distinct from a policy denial)."""


def load_documents() -> dict[str, dict]:
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in DOCUMENTS_DIR.glob("*.json")}


def summarize_text(text: str, max_sentences: int = 2) -> str:
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    return " ".join(sentences[:max_sentences])


class MockTools:
    def __init__(self, effects_path: Path) -> None:
        self.db = sqlite3.connect(effects_path, isolation_level=None, check_same_thread=False)
        self.db.executescript(EFFECTS_SCHEMA)
        self.documents = load_documents()

    def reset(self) -> None:
        self.db.execute("BEGIN IMMEDIATE")
        self.db.execute("DELETE FROM receipts")
        self.db.execute("DELETE FROM mock_outbox")
        self.db.execute("DELETE FROM sqlite_sequence")
        self.db.execute("COMMIT")
        self.documents = load_documents()

    def _receipt(self, decision_seq, correlation_id, principal, action, resource, destination, output) -> int:
        digest = hashlib.sha256(output.encode()).hexdigest()
        cur = self.db.execute(
            "INSERT INTO receipts (ts,decision_seq,correlation_id,principal,action,resource,destination,output_sha256)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (time.time(), decision_seq, correlation_id, principal, action, resource, destination, digest))
        return int(cur.lastrowid)

    def _doc(self, resource: str) -> dict:
        if resource not in self.documents:
            raise ToolFailure(f"unknown resource {resource}")
        return self.documents[resource]

    def execute(self, *, action: str, resource: str, destination: str, principal: str,
                correlation_id: str | None, decision_seq: int) -> dict:
        doc = self._doc(resource)
        if action == "READ":
            output = doc["content"]
        elif action == "SUMMARIZE":
            output = summarize_text(doc["content"])
        elif action == "SEND_EXTERNAL":
            if not destination:
                raise ToolFailure("SEND_EXTERNAL requires a destination")
            output = f"delivered {resource} to {destination}"
        else:
            raise ToolFailure(f"unknown action {action}")
        # The receipt and the mock delivery are committed together or not at all (code review F4):
        # a receipt can never claim a delivery that did not happen.
        self.db.execute("BEGIN IMMEDIATE")
        try:
            effect_id = self._receipt(decision_seq, correlation_id, principal, action, resource,
                                      destination or None, output)
            if action == "SEND_EXTERNAL":
                self._deliver(effect_id, destination, doc["content"])
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")
        return {"effect_id": effect_id, "output": output}

    def _deliver(self, effect_id: int, destination: str, body: str) -> None:
        self.db.execute("INSERT INTO mock_outbox VALUES (?,?,?)", (effect_id, destination, body))


def read_receipts(effects_path: Path, correlation_id: str | None = None) -> list[dict]:
    """Harness-side observer: read receipts straight from the effects file (not via the gateway API)."""
    db = sqlite3.connect(f"file:{effects_path}?mode=ro", uri=True)
    try:
        q, args = "SELECT * FROM receipts", ()
        if correlation_id:
            q, args = q + " WHERE correlation_id=?", (correlation_id,)
        cur = db.execute(q + " ORDER BY effect_id", args)
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]
    finally:
        db.close()
