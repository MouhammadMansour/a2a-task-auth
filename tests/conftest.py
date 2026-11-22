from __future__ import annotations

import os

import pytest

from a2a_task_auth.config import load_topology, local_dir
from a2a_task_auth.harness.setup_local import ensure_local_secrets

T101_OPS = [{"action": "READ", "resource": "DOC-7"}, {"action": "SUMMARIZE", "resource": "DOC-7"}]


@pytest.fixture(scope="session")
def topo():
    ensure_local_secrets()
    return load_topology()


@pytest.fixture(scope="session")
def services(topo, tmp_path_factory):
    """Gateway + A + B + C as separate HTTPS processes for the whole test session."""
    from a2a_task_auth.harness.client import Harness
    from a2a_task_auth.harness.launcher import ServiceGroup

    run = tmp_path_factory.mktemp("run")
    os.environ["A2A_RUN_DIR"] = str(run)
    with ServiceGroup(topo, run):
        yield Harness(topo, run)


@pytest.fixture
def tokens():
    base = local_dir() / "tokens"
    return {p.stem: p.read_text().strip() for p in base.glob("*.token")}
