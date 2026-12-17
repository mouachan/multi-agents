"""What an agent needs in an OpenShell sandbox, where there is no ServiceAccount volume: the MLflow
token and the service CA from the environment (shared/mlflow_auth.py, shared/service_ca.py)."""
import base64
from types import SimpleNamespace

import pytest

from shared import mlflow_auth, service_ca

PEM = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----"
B64 = base64.b64encode(PEM.encode()).decode()      # the gateway refuses newlines in env values


@pytest.fixture(autouse=True)
def no_pod_files(monkeypatch, tmp_path):
    """As in a sandbox: none of the ServiceAccount files."""
    monkeypatch.setattr(service_ca, "SA_SERVICE_CA_PATH", str(tmp_path / "absent-ca"))
    monkeypatch.setattr(mlflow_auth, "SA_TOKEN_PATH", str(tmp_path / "absent-token"))
    monkeypatch.setattr(mlflow_auth, "SA_NAMESPACE_PATH", str(tmp_path / "absent-ns"))
    monkeypatch.setattr(service_ca, "_written", None)
    for var in ("SERVICE_CA_FILE", "SERVICE_CA_B64", "MLFLOW_TRACKING_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    # bundle() points these to its file: restored after each test
    for var in service_ca.TRUST_VARIABLES:
        monkeypatch.setenv(var, "")
        monkeypatch.delenv(var)


def settings(**kw):
    return SimpleNamespace(**{"mlflow_tracking_uri": "https://mlflow.ns.svc.cluster.local:8443/mlflow",
                              "mlflow_workspace": "multi-agents", **kw})


def test_service_ca_from_the_environment(monkeypatch):
    assert service_ca.bundle() is None
    monkeypatch.setenv("SERVICE_CA_B64", B64)
    path = service_ca.bundle()
    assert open(path).read().strip() == PEM
    assert service_ca.bundle() == path          # written once


def test_sandbox_trust_bundle_keeps_the_proxy_ca(monkeypatch, tmp_path):
    """OpenShell's bundle (public roots + supervisor proxy CA) stays trusted, with the service CA."""
    proxy = tmp_path / "ca-bundle.crt"
    proxy.write_text("PROXY-CA\n")
    monkeypatch.setenv("SSL_CERT_FILE", str(proxy))
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(proxy))
    monkeypatch.setenv("SERVICE_CA_B64", B64)
    path = service_ca.bundle()
    assert open(path).read().split("\n")[:-1] == PEM.split("\n") + ["PROXY-CA"]
    import os
    assert os.environ["SSL_CERT_FILE"] == os.environ["REQUESTS_CA_BUNDLE"] == path


def test_service_ca_file_wins_over_the_variable(monkeypatch, tmp_path):
    f = tmp_path / "ca.crt"
    f.write_text(PEM)
    monkeypatch.setenv("SERVICE_CA_FILE", str(f))
    monkeypatch.setenv("SERVICE_CA_B64", "b3RoZXI=")
    assert service_ca.bundle() == str(f)


def test_mlflow_token_and_workspace_from_the_environment(monkeypatch):
    assert mlflow_auth.headers(settings()) == {"X-Mlflow-Workspace": "multi-agents"}
    monkeypatch.setenv("MLFLOW_TRACKING_TOKEN", "t0k")
    assert mlflow_auth.headers(settings()) == {"Authorization": "Bearer t0k", "X-Mlflow-Workspace": "multi-agents"}


def test_pod_token_wins_over_the_environment(monkeypatch, tmp_path):
    f = tmp_path / "token"
    f.write_text("pod-token\n")
    monkeypatch.setattr(mlflow_auth, "SA_TOKEN_PATH", str(f))
    monkeypatch.setenv("MLFLOW_TRACKING_TOKEN", "env-token")
    assert mlflow_auth.token() == "pod-token"


def test_configure_points_the_client_to_the_service_ca(monkeypatch):
    import os

    # configure() writes os.environ: these are restored after the test
    for var in ("MLFLOW_TRACKING_URI", "MLFLOW_WORKSPACE", "MLFLOW_TRACKING_SERVER_CERT_PATH"):
        monkeypatch.setenv(var, "")
        monkeypatch.delenv(var)
    monkeypatch.setenv("SERVICE_CA_B64", B64)
    monkeypatch.setenv("MLFLOW_TRACKING_TOKEN", "t0k")
    assert mlflow_auth.configure(settings())
    assert os.environ["MLFLOW_TRACKING_SERVER_CERT_PATH"] == service_ca.bundle()
    assert os.environ["MLFLOW_WORKSPACE"] == "multi-agents"
