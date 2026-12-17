"""Tests of files/openshell/reconcile.py (the OpenShell reconciler) against a fake gateway.

Run from the repository root, in a container (the OpenShell SDK of the gateway's version):
    podman run --rm -v ./:/src:ro,Z -w /src registry.access.redhat.com/ubi9/python-312 \
      bash -c "pip install -q pytest pyyaml httpx openshell==0.1.3 && python -m pytest -q -p no:cacheprovider helm/multi-agents/tests"
"""
import base64
import importlib.util
import json
import re
from pathlib import Path
from types import SimpleNamespace

import grpc
import httpx
import pytest
import yaml

pytest.importorskip("openshell")
from google.protobuf import json_format  # noqa: E402
from openshell._proto import openshell_pb2 as pb  # noqa: E402

CHART = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("reconcile", CHART / "files/openshell/reconcile.py")
rc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rc)

CONTEXT = {"serviceNetwork": ["172.30.0.0/16"],
           "ogx": {"host": "ogx-service.multi-agents.svc.cluster.local", "port": 8321},
           "guardrails": {"host": "multi-agents-guardrails.multi-agents.svc.cluster.local", "port": 80},
           "mlflow": {"host": "mlflow.redhat-ods-applications.svc.cluster.local", "port": 8443},
           "jwks": {"host": "spire-spiffe-oidc-discovery-provider.ztwim.svc.cluster.local", "port": 443}}


def render(path: Path, ctx=CONTEXT) -> str:
    """The few Helm constructs of the policy files: {{ .x.y }}, toJson, {{- with .x }} ... {{- end }}."""
    text = path.read_text()

    def with_block(m):
        key, body = m.group(1), m.group(2)
        if key not in ctx:
            return ""
        body = re.sub(r"\{\{ \$\.serviceNetwork \| toJson \}\}", json.dumps(ctx["serviceNetwork"]), body)
        return re.sub(r"\{\{ \.(\w+) \}\}", lambda v: str(ctx[key][v.group(1)]), body)

    text = re.sub(r"\{\{- with \.(\w+) \}\}(.*?)\{\{- end \}\}", with_block, text, flags=re.S)
    text = text.replace("{{ .serviceNetwork | toJson }}", json.dumps(ctx["serviceNetwork"]))
    return re.sub(r"\{\{ \.(\w+)\.(\w+) \}\}", lambda v: str(ctx[v.group(1)][v.group(2)]), text)


POLICIES = sorted((CHART.parents[1] / "openshell/policies").glob("*-agent-policy.yaml"))


@pytest.mark.parametrize("path", POLICIES, ids=lambda p: p.name)
def test_agent_policies_are_valid_openshell_policies(path):
    doc = yaml.safe_load(render(path))
    msg = pb.SandboxSpec()
    json_format.ParseDict(rc.policy_dict(doc), msg.policy)     # unknown fields would raise
    rules = msg.policy.network_policies
    assert set(rules) == {"ogx", "guardrails", "mlflow", "spire_oidc"}
    for rule in rules.values():
        assert [b.path for b in rule.binaries] == ["/usr/bin/python3.12"]
        for ep in rule.endpoints:
            assert ep.host.endswith(".svc.cluster.local") and list(ep.allowed_ips) == ["172.30.0.0/16"]
    ogx = json_format.MessageToDict(rules["ogx"].endpoints[0])
    assert ogx["protocol"] == "rest" and ogx["enforcement"] == "NETWORK_ENFORCEMENT_MODE_ENFORCE"
    assert json_format.MessageToDict(rules["mlflow"].endpoints[0])["tls"] == "NETWORK_TLS_MODE_SKIP"
    assert msg.policy.landlock.compatibility == "hard_requirement"
    assert "/sandbox" in msg.policy.filesystem.read_write and "/opt/app-root" in msg.policy.filesystem.read_only


def test_policy_without_guardrails_or_spiffe():
    ctx = {k: v for k, v in CONTEXT.items() if k not in ("guardrails", "jwks")}
    doc = yaml.safe_load(render(POLICIES[0], ctx))
    assert set(doc["network_policies"]) == {"ogx", "mlflow"}


def sandbox(tmp_path, **kw):
    policy = tmp_path / "policy.yaml"
    policy.write_text(render(POLICIES[-1]))
    token = tmp_path / "token"
    token.write_text("t0k\n")
    ca = tmp_path / "ca.crt"
    ca.write_text("PEM")
    s = {"workspace": "agents", "name": "postal-agent", "image": "quay.io/x/postal-agent:v1",
         "command": ["/opt/app-root/bin/python", "/opt/app-root/src/agent.py"], "env": {"AGENT_ID": "postal"},
         "envFiles": {"MLFLOW_TRACKING_TOKEN": {"path": str(token)},
                      "SERVICE_CA_B64": {"path": str(ca), "base64": True}},
         "policyFile": str(policy), "port": 8090, "restartPolicy": "always",
         "labels": {"app": "multi-agents", "managed-by": "openshell-reconciler", "agent": "postal"},
         "resources": {}, "serviceDomain": "openshell.localhost"}
    s.update(kw)
    return s


def test_environment_reads_the_files(tmp_path):
    env = rc.environment(sandbox(tmp_path))
    assert env == {"AGENT_ID": "postal", "MLFLOW_TRACKING_TOKEN": "t0k", "SERVICE_CA_B64": base64.b64encode(b"PEM").decode()}


def test_spec_hash_ignores_network_rules_only(tmp_path):
    s = sandbox(tmp_path)
    policy = rc.policy_dict(yaml.safe_load(open(s["policyFile"])))
    env = rc.environment(s)
    h = rc.spec_hash(s, env, policy)
    other_network = json.loads(json.dumps(policy))
    other_network["network_policies"].pop("mlflow")
    assert rc.spec_hash(s, env, other_network) == h
    assert rc.spec_hash({**s, "image": "quay.io/x/postal-agent:v2"}, env, policy) != h
    assert rc.spec_hash(s, {**env, "LOG_LEVEL": "DEBUG"}, policy) != h
    fs = json.loads(json.dumps(policy))
    fs["filesystem"]["read_write"].append("/var/tmp")
    assert rc.spec_hash(s, env, fs) != h


# ---------------------------------------------------------------- a fake gateway

class NotFound(grpc.RpcError):
    def code(self):
        return grpc.StatusCode.NOT_FOUND


class Gateway:
    """Fake OpenShell gateway: the stub calls the reconciler makes, and the SDK client methods."""

    def __init__(self):
        self.sandboxes = {}      # name -> {"spec", "labels", "phase"}
        self.calls = []

    # SandboxClient
    @property
    def _stub(self):
        return self

    def wait_ready(self, name, workspace, timeout_seconds):
        self.sandboxes[name]["phase"] = pb.SANDBOX_PHASE_READY

    def wait_deleted(self, name, workspace, timeout_seconds):
        pass

    def wait_stopped(self, name, workspace, timeout_seconds):
        pass

    def delete(self, name, workspace, allow_missing):
        self.calls.append(("delete", name))
        self.sandboxes.pop(name, None)

    def stop(self, name, workspace):
        self.calls.append(("stop", name))

    def start(self, name, workspace):
        self.calls.append(("start", name))

    def list_all(self, workspace, label_selector):
        return [SimpleNamespace(name=n) for n in self.sandboxes]

    # gRPC stub
    def GetSandbox(self, req, timeout):
        if req.name not in self.sandboxes:
            raise NotFound()
        s = self.sandboxes[req.name]
        sbx = pb.Sandbox()
        sbx.metadata.name = req.name
        sbx.metadata.labels.update(s["labels"])
        sbx.status.phase = s["phase"]
        sbx.status.main_process_started_time.FromSeconds(1)
        return SimpleNamespace(sandbox=sbx)

    def CreateSandbox(self, req, timeout):
        self.calls.append(("create", req.name))
        self.sandboxes[req.name] = {"spec": req.spec, "labels": dict(req.labels), "phase": pb.SANDBOX_PHASE_PROVISIONING,
                                    "exposures": list(req.service_exposures)}

    def GetSandboxConfig(self, req, timeout):
        return SimpleNamespace(policy=self.sandboxes[req.name]["spec"].policy, version=2)

    def UpdateConfig(self, req, timeout):
        self.calls.append(("update", req.sandbox))
        self.sandboxes[req.sandbox]["spec"].policy.CopyFrom(req.policy)
        return SimpleNamespace(version=3)

    def ListServices(self, req, timeout):
        return SimpleNamespace(services=[SimpleNamespace(endpoint=SimpleNamespace(target_port=8090))])


def run(gw, s, healthy=True):
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200 if healthy else 503)))
    r = rc.Reconciler(gw, {"sandboxes": [s]}, http=http)
    r.sandbox(s)
    return r


def test_missing_sandbox_is_created_with_policy_env_and_exposure(tmp_path):
    gw, s = Gateway(), sandbox(tmp_path)
    run(gw, s)
    created = gw.sandboxes["postal-agent"]
    assert gw.calls == [("create", "postal-agent")]
    assert created["spec"].template.image == s["image"] and list(created["spec"].command) == s["command"]
    assert created["spec"].environment["MLFLOW_TRACKING_TOKEN"] == "t0k"
    assert created["spec"].restart_policy == pb.SANDBOX_RESTART_POLICY_ALWAYS
    assert set(created["spec"].policy.network_policies) == {"ogx", "guardrails", "mlflow", "spire_oidc"}
    assert created["labels"]["managed-by"] == "openshell-reconciler" and len(created["labels"]["spec-hash"]) == 16
    exposure = created["exposures"][0]
    assert exposure.target_port == 8090 and exposure.authorization_mode == pb.SERVICE_AUTHORIZATION_MODE_BEARER_PASSTHROUGH


def test_in_sync_sandbox_is_left_alone(tmp_path):
    gw, s = Gateway(), sandbox(tmp_path)
    run(gw, s)
    gw.calls.clear()
    run(gw, s)
    assert gw.calls == []


def test_new_image_recreates_the_sandbox(tmp_path):
    gw, s = Gateway(), sandbox(tmp_path)
    run(gw, s)
    gw.calls.clear()
    run(gw, {**s, "image": "quay.io/x/postal-agent:v2"})
    assert gw.calls == [("delete", "postal-agent"), ("create", "postal-agent")]


def test_network_change_is_applied_live(tmp_path):
    gw, s = Gateway(), sandbox(tmp_path)
    run(gw, s)
    gw.calls.clear()
    policy = Path(s["policyFile"])
    policy.write_text(policy.read_text().replace("path: /v1/checks}", "path: /v1/checks}\n          - allow: {method: GET, path: /v1/health}"))
    run(gw, s)
    assert gw.calls == [("update", "postal-agent")]


@pytest.mark.parametrize("phase", [pb.SANDBOX_PHASE_STOPPED, pb.SANDBOX_PHASE_ERROR])
def test_stopped_or_failed_sandbox_is_started(tmp_path, phase):
    gw, s = Gateway(), sandbox(tmp_path)
    run(gw, s)
    gw.sandboxes["postal-agent"]["phase"] = phase
    gw.calls.clear()
    run(gw, s)
    assert gw.calls == [("stop", "postal-agent"), ("start", "postal-agent")]


def test_unanswered_health_restarts_the_agent(tmp_path, monkeypatch):
    monkeypatch.setattr(rc.time, "sleep", lambda _: None)
    gw, s = Gateway(), sandbox(tmp_path)
    run(gw, s)
    gw.calls.clear()
    run(gw, s, healthy=False)
    assert gw.calls == [("stop", "postal-agent"), ("start", "postal-agent")]


def test_prune_deletes_undesired_sandboxes(tmp_path):
    gw, s = Gateway(), sandbox(tmp_path)
    run(gw, s)
    run(gw, {**s, "name": "tenders-agent"})
    gw.calls.clear()
    r = rc.Reconciler(gw, {"sandboxes": [s]}, http=httpx.Client())
    r.prune({"workspace": "agents", "selector": "app=multi-agents"})
    assert gw.calls == [("delete", "tenders-agent")]
