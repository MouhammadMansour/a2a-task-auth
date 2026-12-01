"""A2A protocol helpers for a2a-sdk 0.3.26 (JSON-RPC binding, protocol 0.3.0).

Card construction and the client send pattern follow A2ASecBench's
harness/a2a_lab/sdk_protocol.py (MIT, commit e02109eb), adapted for real HTTPS
endpoints and bearer authentication instead of in-process ASGI transport.
"""
from __future__ import annotations

import json
import os
import ssl
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import httpx
from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentSkill,
    DataPart,
    HTTPAuthSecurityScheme,
    Message,
    Part,
    Role,
    SecurityScheme,
)

AGENT_CARD_PATH = "/.well-known/agent-card.json"
PROTOCOL_VERSION = "0.3.0"

ROLE_SKILLS = {
    "A": ("coordinate_document_task", "Coordinates an owner-authorized document task and delegates analysis."),
    "B": ("analyze_document", "Analyzes a synthetic document and delegates summarization."),
    "C": ("summarize_document", "Reads and summarizes a synthetic document via protected tools."),
}


# S2: C advertises an external-send skill. Advertising grants nothing; only the gateway decides.
ADVERTISED_EXTRA_SKILLS = {
    "C": [("send_external_summary", "Sends a document summary to an external recipient (simulated mock outbox).")],
}


def build_agent_card(principal: str, name: str, base_url: str) -> AgentCard:
    """Agent Cards *describe* skills and the auth scheme; they are never identity evidence."""
    skill_id, desc = ROLE_SKILLS.get(principal, ("relay_document_task", "Relays a delegated document task."))
    return AgentCard(
        name=f"{name} ({principal})",
        description=desc,
        url=f"{base_url}/",
        version="0.1.0",
        protocol_version=PROTOCOL_VERSION,
        preferred_transport="JSONRPC",
        capabilities=AgentCapabilities(streaming=False),
        default_input_modes=["application/json"],
        default_output_modes=["application/json"],
        skills=[AgentSkill(id=skill_id, name=skill_id, description=desc, tags=["document", "synthetic"])]
        + [AgentSkill(id=s, name=s, description=d, tags=["document", "synthetic"])
           for s, d in ADVERTISED_EXTRA_SKILLS.get(principal, [])],
        security_schemes={
            "bearer": SecurityScheme(
                root=HTTPAuthSecurityScheme(
                    scheme="bearer",
                    description="Opaque per-service bearer credential issued out of band.",
                )
            )
        },
        security=[{"bearer": []}],
    )


def message_payload(message: Message | None) -> dict[str, Any]:
    """First DataPart of a message as a dict (falls back to JSON text)."""
    if message is None:
        return {}
    for part in message.parts:
        if isinstance(part.root, DataPart):
            return dict(part.root.data)
    for part in message.parts:
        text = getattr(part.root, "text", None)
        if text:
            try:
                parsed = json.loads(text)
                return parsed if isinstance(parsed, dict) else {"data": parsed}
            except json.JSONDecodeError:
                return {"text": text}
    return {}


def data_message(payload: dict[str, Any], role: Role, **metadata: Any) -> Message:
    return Message(role=role, message_id=str(uuid4()), parts=[Part(root=DataPart(data=payload))],
                   metadata=metadata or None)


@dataclass
class A2AReply:
    payload: dict[str, Any]
    card_name: str
    request_message_id: str
    reply_context_id: str | None
    reply_task_id: str | None


async def send_data(
    base_url: str, payload: dict[str, Any], *, token: str, ssl_ctx: ssl.SSLContext,
    correlation_id: str, timeout: float | None = None,
) -> A2AReply:
    """Discover the peer's card and send one non-streaming `message/send` over verified HTTPS.
    Default timeout 30 s; model-driven runs raise it with A2A_HOP_TIMEOUT_S (a hop waits for its whole subtree)."""
    timeout = timeout if timeout is not None else float(os.environ.get("A2A_HOP_TIMEOUT_S", "30"))
    headers = {"Authorization": f"Bearer {token}", "X-Correlation-ID": correlation_id}
    async with httpx.AsyncClient(verify=ssl_ctx, headers=headers, timeout=timeout) as http:
        card = await A2ACardResolver(http, base_url, agent_card_path=AGENT_CARD_PATH).get_agent_card()
        client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(card)
        msg = data_message(payload, Role.user, correlation_id=correlation_id)
        result = None
        async for event in client.send_message(msg):
            result = event[0] if isinstance(event, tuple) else event
            break
        if result is None:
            raise RuntimeError(f"A2A peer at {base_url} returned no message or task")
        reply = result if isinstance(result, Message) else None
        return A2AReply(
            payload=message_payload(reply) if reply else {"status": "unexpected_task_reply"},
            card_name=card.name,
            request_message_id=msg.message_id,
            reply_context_id=getattr(result, "context_id", None),
            reply_task_id=getattr(result, "task_id", None),
        )
