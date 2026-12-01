"""Start/stop the gateway and agents as separate OS processes and wait until they serve HTTPS."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

from a2a_task_auth.a2a_io import AGENT_CARD_PATH
from a2a_task_auth.config import PROJECT_ROOT, Topology, local_dir
from a2a_task_auth.security import client_ssl_context


class ServiceGroup:
    def __init__(self, topo: Topology, run_dir: Path) -> None:
        self.topo, self.run_dir = topo, run_dir
        self.procs: dict[str, subprocess.Popen] = {}

    def start(self, timeout: float = 30.0) -> None:
        env = {**os.environ, "A2A_RUN_DIR": str(self.run_dir), "A2A_LOCAL_DIR": str(local_dir()),
               "PYTHONPATH": str(PROJECT_ROOT / "src"),
               # every service process rebuilds the same topology (depth, ports) as the harness
               "A2A_DEPTH": str(self.topo.depth), "A2A_PORT_OFFSET": str(self.topo.port_offset)}
        logs = self.run_dir / "proc"
        logs.mkdir(parents=True, exist_ok=True)
        specs = [("GW", ["gateway"])] + [(p, ["agent", p]) for p in self.topo.agents]
        for name, args in specs:
            out = (logs / f"{name}.log").open("w")
            self.procs[name] = subprocess.Popen([sys.executable, "-m", "a2a_task_auth.serve", *args],
                                                env=env, cwd=PROJECT_ROOT, stdout=out, stderr=subprocess.STDOUT)
        self._wait(timeout)

    def _wait(self, timeout: float) -> None:
        ctx = client_ssl_context(local_dir())
        targets = {"GW": f"{self.topo.gateway_url}/health",
                   **{p: f"{self.topo.agent_url(p)}{AGENT_CARD_PATH}" for p in self.topo.agents}}
        deadline = time.monotonic() + timeout
        with httpx.Client(verify=ctx, timeout=2) as http:
            for name, url in targets.items():
                while True:
                    if self.procs[name].poll() is not None:
                        self.stop()
                        raise RuntimeError(f"{name} exited early; see {self.run_dir / 'proc' / (name + '.log')}")
                    try:
                        if http.get(url).status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    if time.monotonic() > deadline:
                        self.stop()
                        raise TimeoutError(f"{name} did not become ready at {url}")
                    time.sleep(0.2)

    def stop(self) -> None:
        for p in self.procs.values():
            if p.poll() is None:
                p.terminate()
        for p in self.procs.values():
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
        self.procs.clear()

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()
