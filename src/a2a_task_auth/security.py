"""Local service authentication: TLS material and opaque bearer credentials.

Trust model:
- A local CA (generated once into .local/) signs one server certificate per service.
  Clients verify servers against that CA only; verification is never disabled.
- Each principal gets a random opaque bearer token. Servers hold only SHA-256 hashes
  (token_registry.json) and map a presented token to a principal at the receiving boundary.
  Each process loads only its *own* raw token.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import json
import secrets
import ssl
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from starlette.authentication import (
    AuthCredentials,
    AuthenticationBackend,
    AuthenticationError,
    SimpleUser,
)
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse

# ---------------------------------------------------------------- TLS


def _write_key(key, path: Path) -> None:
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )


def generate_local_pki(base: Path, services: list[str], host: str = "127.0.0.1") -> None:
    """Create a local CA and one server certificate per service (Python 3.13 strict-X509 compatible)."""
    certs = base / "certs"
    certs.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "a2a-task-auth local research CA")])
    ca_ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True
        )
        .add_extension(ca_ski, critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    (base / "ca.pem").write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    _write_key(ca_key, base / "ca.key")

    for svc in services:
        key = ec.generate_private_key(ec.SECP256R1())
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"service-{svc}")]))
            .issuer_name(ca_name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=90))
            .add_extension(
                x509.SubjectAlternativeName(
                    [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address(host))]
                ),
                critical=False,
            )
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(
                x509.KeyUsage(True, False, False, False, False, False, False, False, False), critical=True
            )
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski), critical=False
            )
            .sign(ca_key, hashes.SHA256())
        )
        (certs / f"{svc}.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        _write_key(key, certs / f"{svc}.key")


def server_cert_files(base: Path, service: str) -> tuple[str, str]:
    return str(base / "certs" / f"{service}.pem"), str(base / "certs" / f"{service}.key")


def client_ssl_context(base: Path) -> ssl.SSLContext:
    """Verifying client context that trusts only the local research CA."""
    ctx = ssl.create_default_context(cafile=str(base / "ca.pem"))
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    return ctx


# ---------------------------------------------------------------- bearer tokens


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def generate_tokens(base: Path, principals: list[str]) -> None:
    tokens = base / "tokens"
    tokens.mkdir(parents=True, exist_ok=True)
    registry = {}
    for p in principals:
        tok = secrets.token_urlsafe(32)
        (tokens / f"{p}.token").write_text(tok)
        registry[_hash(tok)] = p
    (base / "token_registry.json").write_text(json.dumps(registry, indent=2))


def load_own_token(base: Path, principal: str) -> str:
    return (base / "tokens" / f"{principal}.token").read_text().strip()


class TokenRegistry:
    """Maps a presented bearer token to a principal using only stored hashes."""

    def __init__(self, base: Path) -> None:
        self._by_hash: dict[str, str] = json.loads((base / "token_registry.json").read_text())

    def resolve(self, token: str) -> str | None:
        return self._by_hash.get(_hash(token))


class BearerAuthBackend(AuthenticationBackend):
    def __init__(self, registry: TokenRegistry) -> None:
        self.registry = registry

    async def authenticate(self, conn: HTTPConnection):
        header = conn.headers.get("authorization")
        if not header:
            return None  # unauthenticated; RequirePrincipal decides whether that is allowed
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise AuthenticationError("malformed authorization header")
        principal = self.registry.resolve(token.strip())
        if principal is None:
            raise AuthenticationError("unknown credential")
        return AuthCredentials(["authenticated"]), SimpleUser(principal)


def auth_error(conn: HTTPConnection, exc: Exception) -> JSONResponse:
    return JSONResponse({"error": "unauthenticated", "detail": str(exc)}, status_code=401)


class RequirePrincipal:
    """ASGI middleware (runs after AuthenticationMiddleware): every non-public path needs an
    authenticated principal, and optionally one from an allow-list (ordinary application check)."""

    def __init__(self, app, public_paths: set[str], allowed: set[str] | None = None) -> None:
        self.app, self.public_paths, self.allowed = app, public_paths, allowed

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] not in self.public_paths:
            user = scope.get("user")
            if user is None or not user.is_authenticated:
                return await JSONResponse({"error": "unauthenticated"}, 401)(scope, receive, send)
            if self.allowed is not None and user.username not in self.allowed:
                return await JSONResponse(
                    {"error": "forbidden_caller", "principal": user.username}, 403
                )(scope, receive, send)
        await self.app(scope, receive, send)
