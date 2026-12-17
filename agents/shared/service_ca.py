"""CA bundle of the cluster's internal HTTPS services (OpenShift service CA: MLflow, SPIRE OIDC).

In a pod it is mounted with the ServiceAccount (service-ca.crt). An OpenShell sandbox has no
Kubernetes volumes: its runtime passes the bundle in SERVICE_CA_B64 (the PEM, base64-encoded: the
gateway refuses environment values with newlines; a public certificate); SERVICE_CA_FILE names an
existing file instead.

In the sandbox, OpenShell points SSL_CERT_FILE / REQUESTS_CA_BUNDLE to its own bundle (public roots +
the CA of the supervisor proxy, which terminates the TLS of inspected endpoints), and requests lets
that variable override a session's CA (the OTLP exporter's). The service CA is therefore appended
to a copy of that bundle, and both variables point to the copy: every client trusts the proxy and
the internal services relayed without inspection (policy endpoints with "tls: skip").
"""
import base64
import logging
import os
import tempfile
from typing import Optional

logger = logging.getLogger(__name__)

SA_SERVICE_CA_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/service-ca.crt"
TRUST_VARIABLES = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE")

_written: Optional[str] = None


def _read(path: str) -> str:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def bundle() -> Optional[str]:
    """Path of a bundle that holds the service CA, or None (then the default trust store applies)."""
    global _written
    if os.path.exists(SA_SERVICE_CA_PATH):
        return SA_SERVICE_CA_PATH
    path = os.getenv("SERVICE_CA_FILE", "")
    if path and os.path.exists(path):
        return path
    encoded = os.getenv("SERVICE_CA_B64", "").strip()
    if not encoded:
        return None
    if _written and os.path.exists(_written):
        return _written
    parts = [base64.b64decode(encoded).decode().strip()]
    for var in TRUST_VARIABLES:
        current = _read(os.getenv(var, ""))
        if current and current not in parts:
            parts.append(current)
    fd, target = tempfile.mkstemp(prefix="ca-bundle-", suffix=".crt")
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(parts) + "\n")
    for var in TRUST_VARIABLES:
        os.environ[var] = target
    _written = target
    logger.info("Service CA added to the trust bundle %s (%d sources)", target, len(parts))
    return target
