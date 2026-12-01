"""Generate local secrets: CA, per-service TLS certs, per-principal bearer tokens.

    python -m a2a_task_auth.harness.setup_local [--force]
"""
from __future__ import annotations

import argparse
import json

from a2a_task_auth.config import load_topology, local_dir
from a2a_task_auth.security import generate_local_pki, generate_tokens


def ensure_local_secrets(force: bool = False) -> bool:
    """Create missing secrets. Tokens are regenerated when the topology gains a principal."""
    base = local_dir()
    topo = load_topology()
    base.mkdir(parents=True, exist_ok=True)
    changed = False
    if force or not all((base / "certs" / f"{s}.pem").exists() for s in topo.all_services) \
            or not (base / "ca.pem").exists():
        generate_local_pki(base, topo.all_services, topo.host)
        changed = True
    registry = base / "token_registry.json"
    known = set(json.loads(registry.read_text()).values()) if registry.exists() else set()
    if force or not set(topo.principals) <= known:
        generate_tokens(base, topo.principals)
        changed = True
    return changed


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="regenerate even if secrets exist")
    created = ensure_local_secrets(ap.parse_args().force)
    print(f"{'created' if created else 'kept existing'} local secrets in {local_dir()}")
