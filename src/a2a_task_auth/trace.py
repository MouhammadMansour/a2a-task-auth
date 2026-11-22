"""Append-only JSONL event trace, one file per service process. Never log credentials."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


class TraceWriter:
    def __init__(self, path: Path, service: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path, self.service = path, service

    def emit(self, event: str, **fields: Any) -> None:
        record = {"ts": time.time(), "mono_ns": time.perf_counter_ns(), "service": self.service,
                  "event": event, **fields}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, default=str) + "\n")


def read_trace(directory: Path) -> list[dict[str, Any]]:
    events = []
    for f in sorted(directory.glob("*.jsonl")):
        events += [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line]
    return sorted(events, key=lambda e: e["ts"])
