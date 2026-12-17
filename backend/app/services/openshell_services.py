"""A2A agents running in OpenShell sandboxes (Helm agents.runtime=openshell): their service URLs.

The OpenShell gateway exposes a service of a sandbox (service forwarding, bearer passthrough) at a URL
named after the sandbox and its workspace, e.g. https://agents--postal-agent.openshell.localhost:8080/.
That host is not in the cluster DNS; the gateway certificate covers it (built-in SAN
*.openshell.localhost) and the gateway routes the request by its TLS SNI / Host. In the cluster the
backend sends these requests to the gateway Service (OPENSHELL_SERVICE_GATEWAY, host:port) with the
URL's host as SNI and Host header, trusting the gateway CA (OPENSHELL_SERVICE_CA_FILE). Other URLs
(agents in pods) are untouched.
"""
import logging
import ssl
from typing import Optional

import httpx

logger = logging.getLogger(__name__)


def agent_name(url: str) -> str:
    """Name of the agent of an A2A URL: "postal-agent" for http://postal-agent.<ns>.svc.cluster.local:8090
    and for https://agents--postal-agent.openshell.localhost:8080 (<workspace>--<sandbox>)."""
    return httpx.URL(url).host.split(".")[0].split("--")[-1]


class ServiceGatewayTransport(httpx.AsyncBaseTransport):
    """Sends the requests for <x>.<domain> to the OpenShell gateway Service, SNI and Host unchanged."""

    def __init__(self, gateway: str, domain: str, inner: httpx.AsyncBaseTransport):
        host, _, port = gateway.rpartition(":")
        self.host, self.port = host, int(port)
        self.domain = domain.lstrip(".").lower()
        self.inner = inner

    def routed(self, host: str) -> bool:
        host = host.lower()
        return host.endswith("." + self.domain)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if self.routed(host):
            request.url = request.url.copy_with(host=self.host, port=self.port)
            request.extensions = {**request.extensions, "sni_hostname": host}
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


def transport(gateway: str, domain: str, ca_file: str) -> Optional[httpx.AsyncBaseTransport]:
    """The transport of the A2A client, or None (default transport) without OpenShell agents."""
    if not (gateway and domain):
        return None
    ctx = ssl.create_default_context()
    if ca_file:
        ctx.load_verify_locations(cafile=ca_file)
    logger.info("A2A agents under *.%s are reached through the OpenShell gateway %s", domain, gateway)
    return ServiceGatewayTransport(gateway, domain, httpx.AsyncHTTPTransport(verify=ctx))
