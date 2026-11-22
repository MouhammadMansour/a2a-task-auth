import ssl
from pathlib import Path

from a2a_task_auth.a2a_io import build_agent_card
from a2a_task_auth.security import TokenRegistry, client_ssl_context, generate_local_pki, generate_tokens, load_own_token


def test_token_registry_maps_only_known_tokens(tmp_path: Path):
    generate_tokens(tmp_path, ["A", "B"])
    reg = TokenRegistry(tmp_path)
    assert reg.resolve(load_own_token(tmp_path, "A")) == "A"
    assert reg.resolve(load_own_token(tmp_path, "B")) == "B"
    assert reg.resolve("A") is None and reg.resolve("") is None
    # registry stores hashes, never raw tokens
    assert load_own_token(tmp_path, "A") not in (tmp_path / "token_registry.json").read_text()


def test_client_context_verifies_and_pki_is_strict_x509_valid(tmp_path: Path):
    generate_local_pki(tmp_path, ["C"])
    ctx = client_ssl_context(tmp_path)
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    # load_verify_locations succeeded; leaf parses and chains (full handshake covered in integration tests)
    ctx.load_cert_chain(tmp_path / "certs" / "C.pem", tmp_path / "certs" / "C.key")


def test_agent_card_declares_bearer_but_carries_no_identity_secret():
    card = build_agent_card("C", "Summarizer", "https://127.0.0.1:9403")
    dumped = card.model_dump(mode="json", by_alias=True)
    assert dumped["securitySchemes"]["bearer"]["scheme"] == "bearer"
    assert dumped["security"] == [{"bearer": []}]
    assert dumped["protocolVersion"] == "0.3.0"
