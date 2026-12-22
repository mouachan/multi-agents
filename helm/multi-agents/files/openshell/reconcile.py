"""OpenShell reconciler of the multi-agents demo (OpenShift AI 3.6, OpenShell 0.1.3, Technology Preview).

Runs with the automation identity (Keycloak client credentials, realm role openshell-admin) from the
Helm post-install/post-upgrade hook (Argo CD PostSync) and a CronJob (templates/openshell/reconciler.yaml).
The desired state is DESIRED_FILE (JSON rendered by the chart):

  workspaces  [name]                            created when missing
  members     [{workspace, subjectFile, role}]  added when missing (e.g. the sandbox-server identity,
                                                which needs membership of its workspace for run_python)
  sandboxes   [{workspace, name, image, command, env, envFiles, policyFile, port, restartPolicy,
                labels, resources, serviceDomain}]
  prune       [{workspace, selector}]           sandboxes matching the selector and not desired are
                                                deleted (an agent turned off)

For each sandbox:
  missing                      created: policy, environment, command, restart policy, resources,
                               service exposure of its port (bearer passthrough: the agent checks the
                               caller's JWT-SVID itself)
  spec hash label differs      deleted and created again: image, command, environment, filesystem /
                               Landlock / process rules are fixed at creation
  network rules differ         updated live (UpdateConfig), the sandbox keeps running
  Stopped / Error / Completed  started: a lost pod (node restart, eviction) stops the sandbox, the
                               restart policy only covers exits of the agent process
  Ready, /health unanswered    stopped and started, when its process has run for a while, two
                               probes through the service URL failed and it still does not answer
                               after RECOVER_SECONDS (a pod being replaced comes back by itself)
  service exposure missing     exposed again
Secrets are never logged: the environment is logged by name only. Exit code 1 when an item failed
(after trying all of them), so the CronJob shows it.
"""
import base64
import hashlib
import json
import logging
import os
import ssl
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import grpc
import httpx
import yaml
from google.protobuf import json_format
from openshell import ClientCredentialsAuth, SandboxClient, TlsConfig
from openshell._proto import datamodel_pb2 as dm
from openshell._proto import openshell_pb2 as pb
from openshell._proto import sandbox_pb2 as sb

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("openshell-reconciler")

ENDPOINT = os.getenv("OPENSHELL_ENDPOINT", "openshell.openshell.svc:8080")
CLIENT_DIR = Path(os.getenv("OPENSHELL_CLIENT_DIR", "/etc/openshell/client"))
ISSUER = os.getenv("OPENSHELL_OIDC_ISSUER", "")
DESIRED_FILE = os.getenv("DESIRED_FILE", "/etc/openshell/desired/desired.json")
SERVICE_GATEWAY = os.getenv("OPENSHELL_SERVICE_GATEWAY", "openshell.openshell.svc.cluster.local:8080")
RPC_TIMEOUT = float(os.getenv("OPENSHELL_RPC_TIMEOUT", "180"))      # a delete takes ~30 s
READY_TIMEOUT = float(os.getenv("READY_TIMEOUT", "600"))
HEALTH_GRACE_SECONDS = int(os.getenv("HEALTH_GRACE_SECONDS", "180"))
# A pod being replaced (deleted, evicted) answers within a minute or two, while the gateway still
# shows the start time of the previous process: waited for before a restart
RECOVER_SECONDS = int(os.getenv("RECOVER_SECONDS", "120"))
HASH_LABEL = "spec-hash"

TLS = {"skip": "NETWORK_TLS_MODE_SKIP", "terminate": "NETWORK_TLS_MODE_TERMINATE",
       "passthrough": "NETWORK_TLS_MODE_PASSTHROUGH"}
ENFORCEMENT = {"enforce": "NETWORK_ENFORCEMENT_MODE_ENFORCE", "audit": "NETWORK_ENFORCEMENT_MODE_AUDIT"}
ACCESS = {"read-only": "NETWORK_ACCESS_PRESET_READ_ONLY", "read-write": "NETWORK_ACCESS_PRESET_READ_WRITE",
          "full": "NETWORK_ACCESS_PRESET_FULL"}
RESTART = {"never": "SANDBOX_RESTART_POLICY_NEVER", "on-failure": "SANDBOX_RESTART_POLICY_ON_FAILURE",
           "always": "SANDBOX_RESTART_POLICY_ALWAYS"}
TO_START = {"SANDBOX_PHASE_STOPPED", "SANDBOX_PHASE_ERROR", "SANDBOX_PHASE_COMPLETED"}


# ---------------------------------------------------------------- desired state

def policy_dict(doc: Dict[str, Any]) -> Dict[str, Any]:
    """OpenShell policy YAML (the CLI's schema) -> fields of the SandboxPolicy message."""
    rules = {}
    for key, rule in (doc.get("network_policies") or {}).items():
        endpoints = []
        for ep in rule.get("endpoints", []):
            ep = dict(ep)
            for field, values in (("tls", TLS), ("enforcement", ENFORCEMENT), ("access", ACCESS)):
                if field in ep:
                    ep[field] = values[ep[field]]
            endpoints.append(ep)
        rules[key] = {"name": rule.get("name", key), "endpoints": endpoints, "binaries": rule.get("binaries", [])}
    return {
        "version": doc.get("version", 1),
        "filesystem": doc.get("filesystem_policy", {}),
        "landlock": doc.get("landlock", {}),
        "process": doc.get("process", {}),
        "network_policies": rules,
    }


def environment(sbx: Dict[str, Any]) -> Dict[str, str]:
    """Plain values plus the values read from mounted files (the MLflow token, the service CA)."""
    env = {k: str(v) for k, v in (sbx.get("env") or {}).items()}
    for var, src in (sbx.get("envFiles") or {}).items():
        raw = Path(src["path"]).read_bytes()
        env[var] = base64.b64encode(raw).decode() if src.get("base64") else raw.decode().strip()
    return env


def spec_hash(sbx: Dict[str, Any], env: Dict[str, str], policy: Dict[str, Any]) -> str:
    """Hash of what only a new sandbox can change (the network rules are updated live)."""
    fixed = {k: policy[k] for k in ("version", "filesystem", "landlock", "process")}
    doc = {"image": sbx["image"], "command": sbx["command"], "env": env, "policy": fixed,
           "restart": sbx.get("restartPolicy", "always"), "port": sbx["port"],
           "resources": sbx.get("resources") or {}}
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()[:16]


def network_of(policy_msg) -> str:
    """Canonical JSON of the network rules of a SandboxPolicy message."""
    d = json_format.MessageToDict(policy_msg, preserving_proto_field_name=True)
    return json.dumps(d.get("network_policies", {}), sort_keys=True)


def service_url(sbx: Dict[str, Any]) -> str:
    return f"https://{sbx['workspace']}--{sbx['name']}.{sbx['serviceDomain']}:{SERVICE_GATEWAY.rsplit(':', 1)[1]}/"


# ---------------------------------------------------------------- gateway

def ws(name: str):
    return dm.WorkspaceSelector(workspace=name)


def code(e: Exception) -> Optional[grpc.StatusCode]:
    cause = e.__cause__ if isinstance(e.__cause__, grpc.RpcError) else e
    return cause.code() if isinstance(cause, grpc.RpcError) else None


class Reconciler:
    def __init__(self, client: SandboxClient, desired: Dict[str, Any], http: Optional[httpx.Client] = None):
        self.c = client
        self.s = client._stub
        self.desired = desired
        self.failed: List[str] = []
        self._http = http

    @property
    def http(self) -> httpx.Client:
        """Client of the sandboxes' service URLs, through the gateway Service (its CA)."""
        if self._http is None:
            ctx = ssl.create_default_context(cafile=str(CLIENT_DIR / "ca.crt"))
            self._http = httpx.Client(transport=_GatewayTransport(ctx), timeout=10)
        return self._http

    def step(self, what: str, fn, *args) -> None:
        try:
            fn(*args)
        except Exception as e:
            log.error("%s: FAILED %s", what, str(e).splitlines()[0][:300])
            self.failed.append(what)

    # ------------------------------------------------ workspaces and members
    def workspace(self, name: str) -> None:
        try:
            self.s.GetWorkspace(pb.GetWorkspaceRequest(name=name), timeout=RPC_TIMEOUT)
            log.info("workspace %s: present", name)
        except Exception as e:
            if code(e) != grpc.StatusCode.NOT_FOUND:
                raise
            self.s.CreateWorkspace(pb.CreateWorkspaceRequest(name=name), timeout=RPC_TIMEOUT)
            log.info("workspace %s: created", name)

    def member(self, m: Dict[str, str]) -> None:
        subject = Path(m["subjectFile"]).read_text().strip()
        role = pb.WORKSPACE_ROLE_ADMIN if m.get("role") == "admin" else pb.WORKSPACE_ROLE_USER
        members = self.s.ListWorkspaceMembers(pb.ListWorkspaceMembersRequest(
            workspace_scope=ws(m["workspace"]), page_size=500), timeout=RPC_TIMEOUT).members
        current = {x.principal_subject: x.role for x in members}
        label = f"{m.get('name', 'member')} ({subject})"
        if subject in current:
            if current[subject] != role:
                log.warning("workspace %s: %s has role %s, kept", m["workspace"], label,
                            pb.WorkspaceRole.Name(current[subject]))
            else:
                log.info("workspace %s: %s is a member", m["workspace"], label)
            return
        self.s.AddWorkspaceMember(pb.AddWorkspaceMemberRequest(workspace_scope=ws(m["workspace"]),
                                                               principal_subject=subject, role=role),
                                  timeout=RPC_TIMEOUT)
        log.info("workspace %s: %s added, role %s", m["workspace"], label, pb.WorkspaceRole.Name(role))

    # ------------------------------------------------ sandboxes
    def get(self, sbx) -> Optional[Any]:
        try:
            return self.s.GetSandbox(pb.GetSandboxRequest(workspace_scope=ws(sbx["workspace"]), name=sbx["name"]),
                                     timeout=RPC_TIMEOUT).sandbox
        except Exception as e:
            if code(e) == grpc.StatusCode.NOT_FOUND:
                return None
            raise

    def create(self, sbx, env, policy, digest) -> None:
        spec = pb.SandboxSpec()
        spec.template.image = sbx["image"]
        if sbx.get("resources"):
            spec.template.resources.update(sbx["resources"])
        json_format.ParseDict(policy, spec.policy)
        spec.environment.update(env)
        spec.command.extend(sbx["command"])
        spec.restart_policy = getattr(pb, RESTART[sbx.get("restartPolicy", "always")])
        req = pb.CreateSandboxRequest(workspace_scope=ws(sbx["workspace"]), spec=spec, name=sbx["name"],
                                      labels={**sbx.get("labels", {}), HASH_LABEL: digest})
        exposure = req.service_exposures.add()
        exposure.target_port = int(sbx["port"])
        exposure.authorization_mode = pb.SERVICE_AUTHORIZATION_MODE_BEARER_PASSTHROUGH
        start = time.time()
        self.s.CreateSandbox(req, timeout=RPC_TIMEOUT)
        log.info("sandbox %s: created (image %s, env %s)", sbx["name"], sbx["image"], ", ".join(sorted(env)))
        self.c.wait_ready(sbx["name"], workspace=sbx["workspace"], timeout_seconds=READY_TIMEOUT)
        log.info("sandbox %s: ready in %.0f s at %s", sbx["name"], time.time() - start, service_url(sbx))

    def delete(self, workspace: str, name: str) -> None:
        self.c.delete(name, workspace=workspace, allow_missing=True)
        self.c.wait_deleted(name, workspace=workspace, timeout_seconds=READY_TIMEOUT)

    def restart(self, sbx, why: str) -> None:
        log.warning("sandbox %s: %s, starting it again", sbx["name"], why)
        try:
            self.c.stop(sbx["name"], workspace=sbx["workspace"])
            self.c.wait_stopped(sbx["name"], workspace=sbx["workspace"], timeout_seconds=READY_TIMEOUT)
        except Exception as e:
            log.info("sandbox %s: stop: %s", sbx["name"], str(e).splitlines()[0][:200])
        self.c.start(sbx["name"], workspace=sbx["workspace"])
        self.c.wait_ready(sbx["name"], workspace=sbx["workspace"], timeout_seconds=READY_TIMEOUT)
        log.info("sandbox %s: ready again", sbx["name"])

    def healthy(self, sbx) -> bool:
        for attempt in range(2):
            try:
                if self.http.get(service_url(sbx) + "health").status_code == 200:
                    return True
            except Exception as e:
                log.info("sandbox %s: /health attempt %d: %s", sbx["name"], attempt + 1, str(e)[:200])
            time.sleep(5)
        return False

    def recovers(self, sbx) -> bool:
        """Whether /health answers within RECOVER_SECONDS."""
        deadline = time.time() + RECOVER_SECONDS
        while time.time() < deadline:
            time.sleep(10)
            try:
                if self.http.get(service_url(sbx) + "health").status_code == 200:
                    return True
            except Exception:
                pass
        return False

    def sandbox(self, sbx: Dict[str, Any]) -> None:
        name, workspace = sbx["name"], sbx["workspace"]
        with open(sbx["policyFile"]) as f:
            policy = policy_dict(yaml.safe_load(f))
        env = environment(sbx)
        digest = spec_hash(sbx, env, policy)
        current = self.get(sbx)
        if current is None:
            return self.create(sbx, env, policy, digest)
        phase = pb.SandboxPhase.Name(current.status.phase)
        if phase == "SANDBOX_PHASE_DELETING":
            log.info("sandbox %s: being deleted, created at the next run", name)
            return
        if current.metadata.labels.get(HASH_LABEL) != digest:
            log.info("sandbox %s: image, command, environment or fixed policy changed (%s -> %s): recreated",
                     name, current.metadata.labels.get(HASH_LABEL, "-"), digest)
            self.delete(workspace, name)
            return self.create(sbx, env, policy, digest)

        config = self.s.GetSandboxConfig(sb.GetSandboxConfigRequest(workspace_scope=ws(workspace), name=name),
                                         timeout=RPC_TIMEOUT)
        wanted = pb.SandboxSpec()
        json_format.ParseDict(policy, wanted.policy)
        if network_of(config.policy) != network_of(wanted.policy):
            req = pb.UpdateConfigRequest(workspace_scope=ws(workspace), sandbox=name)
            req.policy.CopyFrom(wanted.policy)
            r = self.s.UpdateConfig(req, timeout=RPC_TIMEOUT)
            log.info("sandbox %s: network rules updated live (policy version %d)", name, r.version)
        else:
            log.info("sandbox %s: policy v%d in force", name, config.version)

        services = self.s.ListServices(pb.ListServicesRequest(workspace_scope=ws(workspace), sandbox=name),
                                       timeout=RPC_TIMEOUT).services
        if not any(sv.endpoint.target_port == int(sbx["port"]) for sv in services):
            self.s.ExposeService(pb.ExposeServiceRequest(
                workspace_scope=ws(workspace), sandbox=name, target_port=int(sbx["port"]), domain=True,
                authorization_mode=pb.SERVICE_AUTHORIZATION_MODE_BEARER_PASSTHROUGH), timeout=RPC_TIMEOUT)
            log.info("sandbox %s: port %s exposed again", name, sbx["port"])

        if phase in TO_START:
            return self.restart(sbx, f"phase {phase} (exit code {current.status.exit_code})")
        if phase != "SANDBOX_PHASE_READY":
            log.info("sandbox %s: %s, checked at the next run", name, phase)
            return
        started = current.status.main_process_started_time.ToSeconds()
        if started and time.time() - started > HEALTH_GRACE_SECONDS and not self.healthy(sbx):
            if self.recovers(sbx):
                log.info("sandbox %s: /health answers again (its pod was being replaced)", name)
            else:
                return self.restart(sbx, "Ready but /health does not answer")
        log.info("sandbox %s: ready, %s (restarts: %d)", name, service_url(sbx), current.status.restart_count)

    def prune(self, p: Dict[str, str]) -> None:
        keep = {s["name"] for s in self.desired.get("sandboxes", []) if s["workspace"] == p["workspace"]}
        try:
            refs = self.c.list_all(workspace=p["workspace"], label_selector=p["selector"])
        except Exception as e:
            if code(e) == grpc.StatusCode.NOT_FOUND:      # the workspace was never created
                return
            raise
        for ref in refs:
            if ref.name not in keep:
                log.info("sandbox %s: no longer desired, deleted", ref.name)
                self.delete(p["workspace"], ref.name)

    def run(self) -> int:
        for name in self.desired.get("workspaces", []):
            self.step(f"workspace {name}", self.workspace, name)
        for m in self.desired.get("members", []):
            self.step(f"member {m.get('name')} of {m['workspace']}", self.member, m)
        for sbx in self.desired.get("sandboxes", []):
            self.step(f"sandbox {sbx['name']}", self.sandbox, sbx)
        for p in self.desired.get("prune", []):
            self.step(f"prune {p['workspace']}", self.prune, p)
        if self.failed:
            log.error("failed: %s", "; ".join(self.failed))
            return 1
        log.info("in sync")
        return 0


class _GatewayTransport(httpx.BaseTransport):
    """Service URLs (https://<workspace>--<sandbox>.<domain>:<port>/) to the gateway Service, SNI kept."""

    def __init__(self, ctx: ssl.SSLContext):
        self.host, port = SERVICE_GATEWAY.rsplit(":", 1)
        self.port = int(port)
        self.inner = httpx.HTTPTransport(verify=ctx)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        request.url = request.url.copy_with(host=self.host, port=self.port)
        request.extensions = {**request.extensions, "sni_hostname": host}
        return self.inner.handle_request(request)


def main() -> int:
    with open(DESIRED_FILE) as f:
        desired = json.load(f)
    auth = ClientCredentialsAuth(issuer=ISSUER, client_id=(CLIENT_DIR / "client-id").read_text().strip(),
                                 client_secret=lambda: (CLIENT_DIR / "client-secret").read_text().strip())
    client = SandboxClient(ENDPOINT, tls=TlsConfig(ca_path=CLIENT_DIR / "ca.crt"), client_credentials=auth,
                           timeout=RPC_TIMEOUT)
    with client:
        for attempt in range(1, 31):          # after a cluster restart the gateway may answer late
            try:
                user = client._stub.GetCurrentUser(pb.GetCurrentUserRequest(), timeout=30)
                log.info("gateway %s, identity %s (%s)", ENDPOINT, user.display_name, ", ".join(
                    r for r in user.roles if r.startswith("openshell")))
                break
            except Exception as e:
                log.info("waiting for the gateway (%d/30): %s", attempt, str(e).splitlines()[0][:200])
                time.sleep(10)
        else:
            log.error("gateway %s unreachable", ENDPOINT)
            return 1
        return Reconciler(client, desired).run()


if __name__ == "__main__":
    sys.exit(main())
