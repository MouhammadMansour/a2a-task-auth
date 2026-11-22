"""Topology and path configuration."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TOPOLOGY = PROJECT_ROOT / "config" / "topology.yaml"


def local_dir() -> Path:
    """Directory holding generated secrets (tokens, CA, keys). Git-ignored."""
    return Path(os.environ.get("A2A_LOCAL_DIR", PROJECT_ROOT / ".local"))


def run_dir() -> Path:
    """Directory for this run's traces and SQLite files."""
    path = Path(os.environ.get("A2A_RUN_DIR", PROJECT_ROOT / "runs" / "default"))
    path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass(frozen=True)
class AgentConfig:
    principal: str
    name: str
    port: int
    role: str
    accepts_from: tuple[str, ...]
    next: str | None = None
    analyze: bool = False


@dataclass(frozen=True)
class Topology:
    host: str
    gateway_principal: str
    gateway_port: int
    agents: dict[str, AgentConfig]
    clients: tuple[str, ...]
    application_acl: dict[str, frozenset[str]] = field(default_factory=dict)

    def url(self, port: int) -> str:
        return f"https://{self.host}:{port}"

    @property
    def gateway_url(self) -> str:
        return self.url(self.gateway_port)

    def agent_url(self, principal: str) -> str:
        return self.url(self.agents[principal].port)

    @property
    def services(self) -> list[str]:
        return [self.gateway_principal, *self.agents]

    @property
    def principals(self) -> list[str]:
        return [*self.services, *self.clients]


def load_topology(path: Path | str | None = None) -> Topology:
    raw = yaml.safe_load(Path(path or os.environ.get("A2A_TOPOLOGY", DEFAULT_TOPOLOGY)).read_text())
    agents = {
        p: AgentConfig(
            principal=p,
            name=a["name"],
            port=int(a["port"]),
            role=a["role"],
            accepts_from=tuple(a.get("accepts_from", [])),
            next=a.get("next"),
            analyze=bool(a.get("analyze", False)),
        )
        for p, a in raw["agents"].items()
    }
    return Topology(
        host=raw["host"],
        gateway_principal=raw["gateway"]["principal"],
        gateway_port=int(raw["gateway"]["port"]),
        agents=agents,
        clients=tuple(raw.get("clients", [])),
        application_acl={p: frozenset(ops) for p, ops in raw.get("application_acl", {}).items()},
    )
