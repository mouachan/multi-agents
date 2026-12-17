"""Caller identity and gateway trust of sandbox-server with the OpenShell 0.1.3 SDK, without network:
the OAuth endpoints are an httpx mock transport, the gateway an in-process gRPC server.

    podman run --rm -v ./backend/mcp_servers:/src:ro,Z -w /src registry.access.redhat.com/ubi9/python-312 bash -c \
      "pip install -q -r shared/requirements.txt -r sandbox_exec_server/requirements.txt pytest && \
       python -m pytest -q -p no:cacheprovider sandbox_exec_server/tests"
"""
import asyncio
import importlib.util
import json
from concurrent import futures
from pathlib import Path
from urllib.parse import parse_qs

import grpc
import httpx
import pytest
from openshell import ClientCredentialsAuth, SandboxClient, TlsConfig
from openshell._proto import openshell_pb2, openshell_pb2_grpc

SERVER = Path(__file__).parent.parent / "server.py"
ISSUER = "https://sso.apps.example.com/realms/sso"
CLIENT_ID = "openshell-sandbox-server-openshell"
ENV = ("OPENSHELL_OIDC_ISSUER", "OPENSHELL_OIDC_CLIENT_ID", "OPENSHELL_OIDC_CLIENT_SECRET",
       "OPENSHELL_BEARER_TOKEN", "OPENSHELL_TLS_DIR", "OPENSHELL_CA_FILE")


def load(monkeypatch, **env):
    """server.py with this environment (read at import)."""
    for name in ENV:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    spec = importlib.util.spec_from_file_location("sandbox_server_under_test", SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def ca(tmp_path) -> str:
    path = tmp_path / "ca.crt"
    path.write_text("-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n")    # read, not verified
    return str(path)


@pytest.fixture
def oidc(monkeypatch, ca):
    return load(monkeypatch, OPENSHELL_OIDC_ISSUER=ISSUER, OPENSHELL_OIDC_CLIENT_ID=CLIENT_ID,
                OPENSHELL_OIDC_CLIENT_SECRET="s3cret", OPENSHELL_CA_FILE=ca)


class Keycloak:
    """Discovery and token endpoints; records the token requests."""

    def __init__(self):
        self.token_requests = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/realms/sso/.well-known/openid-configuration":
            return httpx.Response(200, json={"issuer": ISSUER, "token_endpoint": f"{ISSUER}/protocol/openid-connect/token"})
        if request.url.path == "/realms/sso/protocol/openid-connect/token" and request.method == "POST":
            self.token_requests.append({k: v[0] for k, v in parse_qs(request.content.decode()).items()})
            return httpx.Response(200, json={"access_token": f"token-{len(self.token_requests)}", "expires_in": 300})
        return httpx.Response(404)


def test_oidc_client_credentials_and_the_gateway_ca_only(oidc, ca):
    assert oidc._tls() == TlsConfig(ca_path=Path(ca))          # no client certificate nor key
    auth = oidc._auth()
    assert list(auth) == ["client_credentials"] and isinstance(auth["client_credentials"], ClientCredentialsAuth)
    assert ISSUER in repr(auth["client_credentials"]) and "s3cret" not in repr(auth["client_credentials"])
    assert oidc._auth_mode() == f"oidc client credentials ({CLIENT_ID})"
    with oidc._client() as client:
        assert isinstance(client, SandboxClient)


def test_one_cached_token_for_every_client(oidc):
    """A token per probe or per run would load Keycloak: every client shares one provider."""
    keycloak = Keycloak()
    credentials = oidc._client_credentials()
    credentials._transport = httpx.MockTransport(keycloak)
    assert oidc._auth()["client_credentials"] is oidc._auth()["client_credentials"] is credentials
    assert credentials() == credentials() == "token-1"
    assert keycloak.token_requests == [{"grant_type": "client_credentials", "client_id": CLIENT_ID,
                                        "client_secret": "s3cret"}]


def test_an_issuer_without_client_secret_is_refused(monkeypatch, ca):
    server = load(monkeypatch, OPENSHELL_OIDC_ISSUER=ISSUER, OPENSHELL_OIDC_CLIENT_ID=CLIENT_ID, OPENSHELL_CA_FILE=ca)
    with pytest.raises(RuntimeError, match="OPENSHELL_OIDC_CLIENT_SECRET"):
        server._client()


def test_static_bearer_token(monkeypatch, ca):
    server = load(monkeypatch, OPENSHELL_BEARER_TOKEN="static", OPENSHELL_CA_FILE=ca)
    assert server._auth() == {"bearer_token": "static"} and server._auth_mode() == "bearer token"


def test_mtls_bundle_of_a_gateway_without_oidc(monkeypatch, tmp_path):
    server = load(monkeypatch, OPENSHELL_TLS_DIR=str(tmp_path))
    assert server._tls() == TlsConfig(ca_path=tmp_path / "ca.crt", cert_path=tmp_path / "tls.crt",
                                      key_path=tmp_path / "tls.key")
    assert server._auth() == {} and server._auth_mode() == "mtls client certificate"


class Gateway(openshell_pb2_grpc.OpenShellServicer):
    """Records the authorization metadata of the calls."""

    def __init__(self):
        self.authorization = []

    def Health(self, request, context):
        self.authorization.append(dict(context.invocation_metadata()).get("authorization"))
        return openshell_pb2.HealthResponse(version="0.1.3")


def test_the_gateway_gets_the_bearer_of_the_client_credentials(oidc):
    keycloak, gateway = Keycloak(), Gateway()
    credentials = oidc._client_credentials()
    credentials._transport = httpx.MockTransport(keycloak)
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    openshell_pb2_grpc.add_OpenShellServicer_to_server(gateway, server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        # plaintext is allowed on loopback only; the server's own clients always use TLS (_tls)
        for _ in range(2):
            with SandboxClient(f"127.0.0.1:{port}", **oidc._auth()) as client:
                assert client.health().version == "0.1.3"
    finally:
        server.stop(None)
    assert gateway.authorization == ["Bearer token-1", "Bearer token-1"] and len(keycloak.token_requests) == 1


class FakeClient:
    def __init__(self, list_error=None):
        self.list_error = list_error

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def health(self):
        return openshell_pb2.HealthResponse(version="0.1.3")

    def list(self, *, workspace, page_size):
        if self.list_error:
            raise self.list_error
        return iter([object()])


@pytest.mark.parametrize("list_error, status", [(None, "connected"), (RuntimeError("PERMISSION_DENIED: not a member"), "unavailable")])
def test_health_reports_the_workspace_access(oidc, monkeypatch, list_error, status):
    monkeypatch.setattr(oidc, "_client", lambda: FakeClient(list_error))
    body = json.loads(asyncio.run(oidc.health_check(None)).body)
    gateway = body["openshell"]
    assert body["status"] == "healthy" and gateway["status"] == status
    assert gateway["auth"] == f"oidc client credentials ({CLIENT_ID})" and gateway["workspace"] == "default"
    assert ("not a member" in gateway.get("error", "")) == (list_error is not None)
