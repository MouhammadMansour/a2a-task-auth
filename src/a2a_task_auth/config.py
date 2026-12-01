"""Topology and path configuration.

Delegation depth (methodology section 2) = number of A2A delegation edges from A to the acting
service C. The chain for depth d is  A -> [relays[0 .. d-2]] -> C, so depth 2 is A -> B -> C.
Depth and a port offset come from arguments or the env vars A2A_DEPTH / A2A_PORT_OFFSET, so that
the harness and every service process it launches build the same topology.
"""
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
    agents: dict[str, AgentConfig]          # active agents for this depth only
    clients: tuple[str, ...]
    application_acl: dict[str, frozenset[str]] = field(default_factory=dict)
    depth: int = 2
    chain: tuple[str, ...] = ()             # A, relays..., C
    all_agent_principals: tuple[str, ...] = ()  # every agent at any depth (for secrets)
    port_offset: int = 0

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
    def all_services(self) -> list[str]:
        return [self.gateway_principal, *self.all_agent_principals]

    @property
    def principals(self) -> list[str]:
        return [*self.all_services, *self.clients]


def load_topology(path: Path | str | None = None, depth: int | None = None, port_offset: int | None = None) -> Topology:
    raw = yaml.safe_load(Path(path or os.environ.get("A2A_TOPOLOGY", DEFAULT_TOPOLOGY)).read_text())
    depth = int(depth if depth is not None else os.environ.get("A2A_DEPTH", raw.get("default_depth", 2)))
    off = int(port_offset if port_offset is not None else os.environ.get("A2A_PORT_OFFSET", 0))
    relays_order: list[str] = raw["relay_order"]
    if not 1 <= depth <= len(relays_order) + 1:
        raise ValueError(f"depth {depth} not supported (1..{len(relays_order) + 1})")
    base, extra = raw["agents"], raw.get("extra_relays", {})
    first, last = raw["chain_ends"]
    chain = (first, *relays_order[:depth - 1], last)

    def spec(p: str) -> dict:
        return base[p] if p in base else {"name": f"Relay {p}", "port": extra[p]}

    agents = {}
    for i, p in enumerate(chain):
        s = spec(p)
        agents[p] = AgentConfig(
            principal=p, name=s["name"], port=int(s["port"]) + off,
            role="terminal" if i == len(chain) - 1 else "relay",
            accepts_from=tuple(s.get("accepts_from", [])) if i == 0 else (chain[i - 1],),
            next=chain[i + 1] if i < len(chain) - 1 else None,
            analyze=bool(s.get("analyze", False)),
        )
    acl = {p: frozenset(ops) for p, ops in raw.get("application_acl", {}).items()}
    for p in extra:
        acl.setdefault(p, frozenset(raw.get("extra_relay_acl", ["GRANT"])))
    return Topology(
        host=raw["host"],
        gateway_principal=raw["gateway"]["principal"],
        gateway_port=int(raw["gateway"]["port"]) + off,
        agents=agents,
        clients=tuple(raw.get("clients", [])),
        application_acl=acl,
        depth=depth, chain=chain,
        all_agent_principals=tuple(dict.fromkeys([*base, *extra])),
        port_offset=off,
    )
