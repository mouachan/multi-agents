"""Agents in OpenShell sandboxes (app/services/openshell_services.py): the service URLs printed by the
gateway go to its Service with their host as TLS SNI and Host header; the SPIFFE audience stays
a2a:<agent>. No database needed."""
import httpx
import pytest

from app.core import spiffe
from app.services.openshell_services import ServiceGatewayTransport, agent_name, transport

SANDBOX_URL = "https://agents--postal-agent.openshell.localhost:8080/"


@pytest.mark.parametrize("url, name", [
    ("http://postal-agent.multi-agents.svc.cluster.local:8090", "postal-agent"),
    (SANDBOX_URL, "postal-agent"),
    ("https://agents--claims-agent.openshell.localhost:8080/.well-known/agent-card.json", "claims-agent"),
])
def test_agent_name(url, name):
    assert agent_name(url) == name


class Recorder(httpx.AsyncBaseTransport):
    def __init__(self):
        self.seen = []

    async def handle_async_request(self, request):
        self.seen.append((str(request.url), request.headers.get("host"), request.extensions.get("sni_hostname")))
        return httpx.Response(200, json={})


async def test_service_urls_go_to_the_gateway_service():
    inner = Recorder()
    http = httpx.AsyncClient(transport=ServiceGatewayTransport(
        "openshell.openshell.svc.cluster.local:8080", "openshell.localhost", inner))
    await http.get(SANDBOX_URL + ".well-known/agent-card.json")
    await http.post("http://tenders-agent.multi-agents.svc.cluster.local:8090/", json={})
    assert inner.seen == [
        ("https://openshell.openshell.svc.cluster.local:8080/.well-known/agent-card.json",
         "agents--postal-agent.openshell.localhost:8080", "agents--postal-agent.openshell.localhost"),
        ("http://tenders-agent.multi-agents.svc.cluster.local:8090/",
         "tenders-agent.multi-agents.svc.cluster.local:8090", None),
    ]


def test_no_gateway_no_transport():
    assert transport("", "", "") is None


async def test_jwt_svid_audience_of_a_sandboxed_agent(monkeypatch):
    monkeypatch.setenv("SPIFFE_ENDPOINT_SOCKET", "unix:///spiffe-workload-api/spire-agent.sock")
    audiences = []

    async def token_for(audience):
        audiences.append(audience)
        return "svid"

    monkeypatch.setattr(spiffe, "token_for", token_for)
    request = httpx.Request("POST", SANDBOX_URL)
    await spiffe.add_a2a_auth(request)
    assert audiences == ["a2a:postal-agent"]
    assert request.headers["authorization"] == "Bearer svid"
