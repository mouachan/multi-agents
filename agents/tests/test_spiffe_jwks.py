"""JWT-SVID validation against the SPIRE OIDC discovery keys (shared/spiffe_auth.py), the mode used in
an OpenShell sandbox where the Workload API socket is not available."""
import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from shared import spiffe_auth
from shared.spiffe_auth import InvalidToken, JwksValidator, SpiffeJwtMiddleware

BACKEND = "spiffe://apps.example.org/ns/multi-agents/sa/backend"
AUDIENCE = "a2a:postal-agent"
ISSUER = "https://spire-oidc.apps.example.org"


@pytest.fixture(scope="module")
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def other_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def jwk(key, kid):
    d = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    d.update(kid=kid, alg="RS256", use="sig")
    return d


def svid(key, kid="k1", aud=AUDIENCE, sub=BACKEND, ttl=300, iss=ISSUER, alg="RS256"):
    now = int(time.time())
    return jwt.encode({"aud": [aud], "sub": sub, "exp": now + ttl, "iat": now, "iss": iss},
                      key, algorithm=alg, headers={"kid": kid})


class Keys:
    """A JWKS endpoint whose key set can change; counts the fetches."""

    def __init__(self, *keys):
        self.keys = list(keys)
        self.fetches = 0

    def __call__(self):
        self.fetches += 1
        return {"keys": self.keys}


def test_valid_svid_returns_the_spiffe_id(key):
    v = JwksValidator("https://jwks", fetch=Keys(jwk(key, "k1")))
    assert v.validate(svid(key), AUDIENCE) == BACKEND


@pytest.mark.parametrize("token_args, reason", [
    ({"aud": "a2a:claims-agent"}, "audience"),
    ({"ttl": -120}, "expired"),
])
def test_wrong_audience_or_expired_is_rejected(key, token_args, reason):
    v = JwksValidator("https://jwks", fetch=Keys(jwk(key, "k1")))
    with pytest.raises(InvalidToken):
        v.validate(svid(key, **token_args), AUDIENCE)


def test_signature_by_another_key_is_rejected(key, other_key):
    v = JwksValidator("https://jwks", fetch=Keys(jwk(key, "k1")))
    with pytest.raises(InvalidToken):
        v.validate(svid(other_key, kid="k1"), AUDIENCE)


def test_hmac_and_none_algorithms_are_rejected(key):
    v = JwksValidator("https://jwks", fetch=Keys(jwk(key, "k1")))
    hs = jwt.encode({"aud": [AUDIENCE], "sub": BACKEND, "exp": int(time.time()) + 60}, "secret",
                    algorithm="HS256", headers={"kid": "k1"})
    none = jwt.encode({"aud": [AUDIENCE], "sub": BACKEND, "exp": int(time.time()) + 60}, None,
                      algorithm="none", headers={"kid": "k1"})
    for token in (hs, none):
        with pytest.raises(InvalidToken):
            v.validate(token, AUDIENCE)


def test_unknown_key_refreshes_the_key_set_once(key, other_key):
    keys = Keys(jwk(key, "k1"))
    v = JwksValidator("https://jwks", fetch=keys)
    v.validate(svid(key), AUDIENCE)
    assert keys.fetches == 1
    # SPIRE rotated its signing key: the new kid is fetched after the minimum refresh interval
    keys.keys.append(jwk(other_key, "k2"))
    v._fetched -= spiffe_auth.JWKS_MIN_REFRESH_SECONDS + 1
    assert v.validate(svid(other_key, kid="k2"), AUDIENCE) == BACKEND
    assert keys.fetches == 2
    # a still unknown kid right after: no new fetch (rate limited), rejected
    with pytest.raises(InvalidToken):
        v.validate(svid(other_key, kid="k3"), AUDIENCE)
    assert keys.fetches == 2


def test_issuer_and_trust_domain_are_checked_when_configured(key):
    keys = Keys(jwk(key, "k1"))
    assert JwksValidator("x", issuer=ISSUER, trust_domain="apps.example.org", fetch=keys).validate(
        svid(key), AUDIENCE) == BACKEND
    with pytest.raises(InvalidToken):
        JwksValidator("x", issuer="https://other", fetch=keys).validate(svid(key), AUDIENCE)
    with pytest.raises(InvalidToken):
        JwksValidator("x", trust_domain="other.org", fetch=keys).validate(svid(key), AUDIENCE)


def test_subject_must_be_a_spiffe_id(key):
    v = JwksValidator("x", fetch=Keys(jwk(key, "k1")))
    with pytest.raises(InvalidToken):
        v.validate(svid(key, sub="system:serviceaccount:multi-agents:backend"), AUDIENCE)


def test_mode_follows_the_environment(monkeypatch):
    monkeypatch.delenv("SPIFFE_ENDPOINT_SOCKET", raising=False)
    monkeypatch.delenv("SPIFFE_JWKS_URL", raising=False)
    assert not spiffe_auth.enabled() and spiffe_auth.mode() == "off"
    monkeypatch.setenv("SPIFFE_JWKS_URL", "https://spire-oidc/keys")
    assert spiffe_auth.enabled() and spiffe_auth.mode() == "jwks"
    monkeypatch.setenv("SPIFFE_ENDPOINT_SOCKET", "unix:///spiffe-workload-api/spire-agent.sock")
    assert spiffe_auth.mode() == "workload-api"


# ---------------------------------------------------------------- the ASGI middleware

async def call(mw, path="/", method="POST", token=None):
    sent = []
    headers = [(b"authorization", f"Bearer {token}".encode())] if token else []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        sent.append(message)

    await mw({"type": "http", "method": method, "path": path, "headers": headers}, receive, send)
    return sent[0]["status"], sent


def middleware(key, allowed=("/ns/multi-agents/sa/backend",)):
    seen = {}

    async def app(scope, receive, send):
        seen["caller"] = spiffe_auth.current_caller()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    v = JwksValidator("x", fetch=Keys(jwk(key, "k1")))
    return SpiffeJwtMiddleware(app, audience=AUDIENCE, allowed_paths=allowed, validator=v), seen


async def test_middleware_lets_the_backend_in(key):
    mw, seen = middleware(key)
    status, _ = await call(mw, token=svid(key))
    assert status == 200 and seen["caller"] == BACKEND


async def test_middleware_refuses_missing_invalid_and_other_callers(key, other_key):
    mw, _ = middleware(key)
    assert (await call(mw))[0] == 401
    assert (await call(mw, token=svid(other_key)))[0] == 401
    other = "spiffe://apps.example.org/ns/multi-agents/sa/frontend"
    assert (await call(mw, token=svid(key, sub=other)))[0] == 403


async def test_middleware_keeps_the_agent_card_and_health_public(key):
    mw, _ = middleware(key)
    assert (await call(mw, path="/.well-known/agent-card.json", method="GET"))[0] == 200
    assert (await call(mw, path="/health", method="GET"))[0] == 200
