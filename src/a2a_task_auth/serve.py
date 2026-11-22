"""Process entry point: run one service (gateway or agent) on verified local HTTPS.

    python -m a2a_task_auth.serve gateway
    python -m a2a_task_auth.serve agent A
"""
from __future__ import annotations

import argparse

import uvicorn

from a2a_task_auth.config import load_topology, local_dir
from a2a_task_auth.security import server_cert_files


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["gateway", "agent"])
    ap.add_argument("principal", nargs="?")
    args = ap.parse_args(argv)
    topo = load_topology()
    if args.kind == "gateway":
        from a2a_task_auth.gateway.app import build_gateway
        app, principal, port = build_gateway(topo), topo.gateway_principal, topo.gateway_port
    else:
        from a2a_task_auth.agents.server import build_agent_app
        principal = args.principal
        app, port = build_agent_app(topo, principal), topo.agents[principal].port
    cert, key = server_cert_files(local_dir(), principal)
    uvicorn.run(app, host=topo.host, port=port, ssl_certfile=cert, ssl_keyfile=key,
                log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
