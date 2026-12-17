"""MLflow (RHOAI 3.5) connection settings shared by tracing and the Prompt Registry.

RHOAI MLflow is multi-tenant: requests are authenticated with the pod's
ServiceAccount token (Kubernetes RBAC) and scoped to a workspace (= namespace).
In an OpenShell sandbox (no ServiceAccount volume) the token of the agent's ServiceAccount comes in
MLFLOW_TRACKING_TOKEN, the service CA in SERVICE_CA_B64 and the workspace in MLFLOW_WORKSPACE.
"""
import logging
import os
from typing import Dict, Optional

from . import service_ca
from .config import AgentSettings

logger = logging.getLogger(__name__)

SA_TOKEN_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/token"
SA_NAMESPACE_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/namespace"


def _read(path: str) -> Optional[str]:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def workspace(settings: AgentSettings) -> str:
    return settings.mlflow_workspace or _read(SA_NAMESPACE_PATH) or ""


def ca_bundle() -> Optional[str]:
    return service_ca.bundle()


def token() -> Optional[str]:
    """The pod's ServiceAccount token (read at each call: it is rotated), else MLFLOW_TRACKING_TOKEN."""
    return _read(SA_TOKEN_PATH) or os.getenv("MLFLOW_TRACKING_TOKEN") or None


def headers(settings: AgentSettings) -> Dict[str, str]:
    h: Dict[str, str] = {}
    token_ = token()
    if token_:
        h["Authorization"] = f"Bearer {token_}"
    ws = workspace(settings)
    if ws:
        h["X-Mlflow-Workspace"] = ws
    return h


def configure(settings: AgentSettings) -> bool:
    """Configure the mlflow client (env-based) for the RHOAI server. Returns True if enabled."""
    if not settings.mlflow_tracking_uri:
        return False
    os.environ["MLFLOW_TRACKING_URI"] = settings.mlflow_tracking_uri
    token_ = token()
    if token_:
        os.environ["MLFLOW_TRACKING_TOKEN"] = token_
    ca = ca_bundle()
    if ca:
        os.environ.setdefault("MLFLOW_TRACKING_SERVER_CERT_PATH", ca)
    ws = workspace(settings)
    if ws:
        os.environ["MLFLOW_WORKSPACE"] = ws
    return True
