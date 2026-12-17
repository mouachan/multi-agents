"""SPIFFE workload identity for A2A calls (Zero Trust Workload Identity Manager / SPIRE).

No service mesh needed: the caller (backend) sends a JWT-SVID minted for the
audience "a2a:<agent-name>" as a Bearer token; this middleware validates it and
checks the caller's SPIFFE ID path against an allow-list (e.g. "/ns/multi-agents/sa/backend").

Two ways to validate, chosen from the environment:
  - SPIFFE_ENDPOINT_SOCKET (a pod with the SPIFFE CSI driver mount): the local SPIRE agent
    validates the token (Workload API);
  - SPIFFE_JWKS_URL (an OpenShell sandbox: no CSI volume, and the supervisor's socket is not
    given to the workload): the token's signature is checked against the JWT signing keys that the
    SPIRE OIDC Discovery Provider publishes (JWKS), with its audience and expiry; SPIFFE_ISSUER
    and SPIFFE_TRUST_DOMAIN, when set, must match the token's "iss" and the SPIFFE ID's trust domain.

Public paths (agent card, health) stay open so discovery and probes keep working.
"""
import asyncio
import json
import logging
import os
import threading
import time
from contextvars import ContextVar
from typing import Any, Dict, Iterable, Optional
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

PUBLIC_PATHS = ("/.well-known/", "/health", "/docs", "/openapi.json")
# JWT-SVID algorithms of SPIRE (RSA / EC keys); "none" and HMAC are never accepted
JWT_ALGORITHMS = ["RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256", "PS384", "PS512"]
JWKS_TTL_SECONDS = 300
JWKS_MIN_REFRESH_SECONDS = 30       # an unknown key id refreshes the key set at most this often
CLOCK_SKEW_SECONDS = 30

# SPIFFE ID of the authenticated caller, visible to the executor (returned in the task metadata)
_caller: ContextVar[Optional[str]] = ContextVar("spiffe_caller", default=None)


def current_caller() -> Optional[str]:
    return _caller.get()


def enabled() -> bool:
    return bool(os.getenv("SPIFFE_ENDPOINT_SOCKET") or os.getenv("SPIFFE_JWKS_URL"))


def mode() -> str:
    if os.getenv("SPIFFE_ENDPOINT_SOCKET"):
        return "workload-api"
    return "jwks" if os.getenv("SPIFFE_JWKS_URL") else "off"


class InvalidToken(Exception):
    pass


def spiffe_id_parts(spiffe_id: str) -> tuple[str, str]:
    """("trust.domain", "/path") of spiffe://trust.domain/path."""
    u = urlsplit(spiffe_id)
    if u.scheme != "spiffe" or not u.netloc or u.query or u.fragment:
        raise InvalidToken(f"subject {spiffe_id!r} is not a SPIFFE ID")
    return u.netloc, u.path


class WorkloadApiValidator:
    """Validation by the local SPIRE agent (Workload API socket)."""

    def __init__(self):
        from spiffe import WorkloadApiClient

        self.client = WorkloadApiClient()

    def validate(self, token: str, audience: str) -> str:
        return str(self.client.validate_jwt_svid(token, audience).spiffe_id)


class JwksValidator:
    """Validation against the JWKS of the SPIRE OIDC Discovery Provider (keys cached, refreshed every
    JWKS_TTL_SECONDS and when a token names an unknown key id)."""

    def __init__(self, jwks_url: str, issuer: str = "", trust_domain: str = "",
                 ca_bundle: Optional[str] = None, fetch=None):
        self.jwks_url = jwks_url
        self.issuer = issuer
        self.trust_domain = trust_domain
        self.ca_bundle = ca_bundle
        self._fetch = fetch or self._http_fetch
        self._keys: Dict[str, Any] = {}
        self._fetched = 0.0
        self._lock = threading.Lock()

    def _http_fetch(self) -> Dict[str, Any]:
        import httpx

        r = httpx.get(self.jwks_url, verify=self.ca_bundle or True, timeout=10)
        r.raise_for_status()
        return r.json()

    def _refresh(self) -> None:
        import jwt

        keys = {}
        for jwk in self._fetch().get("keys", []):
            try:
                keys[jwk.get("kid", "")] = jwt.PyJWK(jwk)
            except Exception as e:   # an unsupported key type does not invalidate the others
                logger.warning("JWKS key %s skipped: %s", jwk.get("kid"), e)
        self._keys, self._fetched = keys, time.monotonic()
        logger.info("SPIFFE JWKS loaded from %s: %d keys", self.jwks_url, len(keys))

    def _key(self, kid: str):
        with self._lock:
            age = time.monotonic() - self._fetched
            if not self._keys or age > JWKS_TTL_SECONDS or (kid not in self._keys and age > JWKS_MIN_REFRESH_SECONDS):
                self._refresh()
            key = self._keys.get(kid)
        if key is None:
            raise InvalidToken(f"unknown signing key {kid!r}")
        return key

    def validate(self, token: str, audience: str) -> str:
        import jwt

        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as e:
            raise InvalidToken(f"malformed token: {e}") from e
        alg = header.get("alg", "")
        if alg not in JWT_ALGORITHMS:
            raise InvalidToken(f"algorithm {alg!r} not accepted")
        key = self._key(header.get("kid", ""))
        try:
            claims = jwt.decode(token, key=key.key, algorithms=[alg], audience=audience,
                                issuer=self.issuer or None, leeway=CLOCK_SKEW_SECONDS,
                                options={"require": ["exp", "sub", "aud"]})
        except jwt.PyJWTError as e:
            raise InvalidToken(str(e)) from e
        domain, _ = spiffe_id_parts(claims["sub"])
        if self.trust_domain and domain != self.trust_domain:
            raise InvalidToken(f"trust domain {domain!r} is not {self.trust_domain!r}")
        return claims["sub"]


def validator_from_env():
    if os.getenv("SPIFFE_ENDPOINT_SOCKET"):
        return WorkloadApiValidator()
    from . import service_ca

    return JwksValidator(os.environ["SPIFFE_JWKS_URL"], issuer=os.getenv("SPIFFE_ISSUER", ""),
                         trust_domain=os.getenv("SPIFFE_TRUST_DOMAIN", ""), ca_bundle=service_ca.bundle())


class SpiffeJwtMiddleware:
    """Pure ASGI middleware (keeps A2A SSE streaming untouched)."""

    def __init__(self, app, audience: str, allowed_paths: Iterable[str], validator=None):
        self.app = app
        self.audience = audience
        self.allowed = {p.strip() for p in allowed_paths if p.strip()}
        self.validator = validator or validator_from_env()
        logger.info("SPIFFE JWT-SVID auth enabled (%s, audience=%s, allowed=%s)",
                    type(self.validator).__name__, audience, sorted(self.allowed))

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or (
            scope["method"] == "GET" and scope["path"].startswith(PUBLIC_PATHS)
        ):
            return await self.app(scope, receive, send)

        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        auth = headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            return await _deny(send, 401, "missing JWT-SVID bearer token")
        try:
            caller = await asyncio.to_thread(self.validator.validate, auth[7:].strip(), self.audience)
            _, path = spiffe_id_parts(caller)
        except Exception as e:
            logger.warning("Rejected JWT-SVID: %s", e)
            return await _deny(send, 401, "invalid JWT-SVID")

        if self.allowed and path not in self.allowed:
            logger.warning("SPIFFE ID %s not allowed", caller)
            return await _deny(send, 403, f"caller {caller} not allowed")

        scope.setdefault("state", {})["spiffe_id"] = caller
        _caller.set(caller)
        return await self.app(scope, receive, send)


async def _deny(send, status: int, message: str) -> None:
    body = json.dumps({"error": message}).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
