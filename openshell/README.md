# OpenShell — sandboxed code interpreter for the claims agent

[OpenShell](https://github.com/NVIDIA/OpenShell) (NVIDIA, with Red Hat) runs a command
inside a sandbox enforced by the Linux kernel: Landlock filesystem rules, seccomp, a
private network namespace whose outbound traffic goes through a policy proxy (default
deny), and a supervisor that logs every decision. It is a **Technology Preview** in
Red Hat OpenShift AI 3.6 (OpenShell 0.1.3): not supported with production SLAs, not deployed
by the OpenShift AI operator. The 3.6 docs install it as two Helm releases (gateway, dashboard)
with Red Hat images, Keycloak OIDC and PostgreSQL; this repository deploys the same releases
with the installer's values through Argo CD.

## Why a code interpreter

The agents' tool calls are executed by OGX against the MCP Gateway, not inside the agent
pods. The most valuable place is the code the LLM *generates*:
`run_python` executes it in an OpenShell sandbox with **no network** and a read-only
system, so a model that has been manipulated (e.g. by content of a processed document)
cannot reach the network, read credentials or alter the host, even if NeMo Guardrails did
not catch the manipulation.

```
backend ──A2A + JWT-SVID──▶ claims-agent ──▶ OGX /v1/responses
                                                │ MCP tool run_python
                                                ▼
                                   MCP Gateway (Kuadrant) ──▶ sandbox-server (MCPServer)
                                         Keycloak ◀── client credentials ──┤
                                                                 │ gRPC over HTTPS (gateway CA)
                                                                 │ + OIDC bearer (openshell-user)
                                                                 ▼
                              OpenShell gateway (ns openshell, state in PostgreSQL) ──▶ Sandbox CR
                                                                 ▼
                                   sandbox pod: supervisor + /usr/bin/python3.12 -c <code>
                                   policy: network deny-all, Landlock rw /sandbox /tmp only
```

## Phases

1. **Productized install.** The OpenShift AI 3.6 gateway and dashboard replace the
   upstream development chart (Developer Preview pattern: `0.0.0-dev` chart, `quay.io/opendatahub`
   images, unauthenticated users identified by the gateway's mTLS client certificate).
   Users and workloads authenticate with Keycloak OIDC; `run_python` keeps working.
2. **Agents in sandboxes** (`cluster.sandboxAgents`, off by default): the three A2A agents run
   in OpenShell sandboxes, one sandbox and one policy each, created and kept by a reconciler;
   the backend calls them through the gateway. See
   [Agents in OpenShell sandboxes](#agents-in-openshell-sandboxes).

## Pieces in this repository

| Path | Content |
|---|---|
| `gitops/apps/values.yaml` → `openshell-prereqs`, `openshell`, `openshell-dashboard` | Argo CD applications (`cluster.sandbox`): `helm/openshell` (wave 2), gateway chart `oci://ghcr.io/nvidia/openshell/helm-chart` `0.1.3` and dashboard chart `oci://quay.io/ai-openshell/charts/console` `0.1.5` (wave 3) with the installer's values |
| `helm/openshell` | Namespace `openshell`, Secrets `openshell-gateway-kek` (credential key-encryption key, generated once), `openshell-gateway-db` (URI), `openshell-dashboard-oidc` (client and cookie secrets) |
| `helm/platform-db` → `openshell` | Login role `openshell`, database `openshell_db`, Secret `rhoai-db-openshell` in `rhoai-db` |
| `helm/identity` → `openshell` | Keycloak realm roles and clients (below), credentials in Secrets of the `keycloak` namespace |
| `helm/cluster-operators` → `agentSandbox` | Red Hat build of Agent Sandbox, channel `preview-0.9` (Sandbox API `agents.x-k8s.io/v1beta1`) |
| `openshell/policies/code-sandbox-policy.yaml` | Sandbox policy: `network_policies: {}` (deny all), read-only `/usr /lib /lib64 /etc /proc`, writable `/sandbox /tmp`, Landlock `hard_requirement`, runs as `sandbox` |
| `openshell/sandbox-image/Containerfile` | UBI 9 minimal + `/usr/bin/python3.12` + numpy (`code-sandbox` image) |
| `backend/mcp_servers/sandbox_exec_server/` | MCP server exposing `run_python(code, timeout_s)`; OpenShell Python SDK `openshell==0.1.3` (same version as the gateway), OAuth client credentials |
| `helm/multi-agents` → `mcp.sandbox`, `templates/openshell/` | `sandbox-server` MCPServer (gateway CA, client credentials, policy ConfigMap `sandbox-exec-policy`), the PreSync job building Secret `openshell-sandbox-client`, MCP Gateway registration |
| `agents/claims-agent/agent.py`, `cm.claims-prompts/claims-processing-agent.txt` | `run_python` in the claims tools; prompt: use it for payout computations when available |

`run_python` returns `success`, `exit_code`, `stdout`, `stderr`, `denials` (network /
filesystem denials observed in the sandbox output) and `sandbox` (name, image, policy,
timings). The authoritative OCSF decision events are in the OpenShell supervisor and
gateway logs.

## Identity (Keycloak realm `sso`, from `helm/identity`)

The gateway reads the realm roles of `realm_access.roles`; client IDs follow the guide's
`<name>-<namespace>`:

| Keycloak object | Settings | Used by |
|---|---|---|
| realm role `openshell-admin` | team `equipe-ops` | gateway administrators (workspaces, members, providers) |
| realm role `openshell-user` | teams `equipe-demo-admin`, `equipe-finance`, `equipe-btp`, `equipe-logistique`, `equipe-recherche`; the `sandbox-server` service account | standard users, who also need workspace membership |
| client `openshell-api-openshell` | enabled, no flow, no secret | gateway API audience (`aud`) |
| client `openshell-dashboard-openshell` | confidential, standard flow, PKCE S256, `https://dashboard-openshell.<domain>/oauth2/callback` | dashboard (oauth2-proxy) |
| client `openshell-cli-openshell` | public, standard flow, PKCE S256, `http://127.0.0.1/*` | `openshell` CLI 0.1.3 |
| client `openshell-sandbox-server-openshell` | confidential, client credentials only | `sandbox-server` |
| client `openshell-automation-openshell` | confidential, client credentials only, realm role `openshell-admin` (`openshell.automationClient`, GitOps `cluster.sandboxAgents`) | the reconciler of `helm/multi-agents` |

The dashboard, CLI, `sandbox-server` and automation clients carry the audience mapper
`openshell-gateway-audience`. The roles given to the teams and the client settings are ensured
at every sync; the client secrets are read from Keycloak into `keycloak/openshell-dashboard-client`
and `keycloak/openshell-sandbox-server-client` (which also holds `subject`, the `sub` of the
service account's tokens).

## Install (GitOps, `cluster.sandbox: true`)

Prerequisites of the 3.6 guide: OpenShift AI 3.6 ready, OVN-Kubernetes, a default StorageClass
for the sandbox workspaces, a Keycloak reachable over trusted HTTPS by the gateway, the dashboard
pods, `sandbox-server` and the users (the issuer here is the realm `sso` of the platform's
Keycloak, `cluster.keycloak.issuer`), and pull access to `registry.redhat.io` (cluster pull secret).

No secret is created by hand. In sync order:

| Wave | Application | What it does |
|---|---|---|
| 0 | `cluster-operators` | Agent Sandbox operator |
| 1 | `platform-db` | role `openshell`, database `openshell_db`, URI with `sslmode=require` (the gateway image does not trust the service CA) |
| 1 | `identity` | realm roles, clients, client credentials Secrets (PostSync) |
| 2 | `openshell-prereqs` | namespace, key-encryption key, copies of the database URI and the dashboard client secret (waits for wave 1) |
| 3 | `openshell` | gateway: certgen hook (server certificate with the Route host, client CA bundle `openshell-client-tls`), Deployment, passthrough Route `gateway-openshell.<domain>` |
| 3 | `openshell-dashboard` | dashboard, edge Route `dashboard-openshell.<domain>` |
| 3 | `multi-agents` | Secret `openshell-sandbox-client` (gateway `ca.crt` + client credentials), `sandbox-server` |

Then one manual step (unless `cluster.sandboxAgents` is on: the reconciler does it), kept by
OpenShell in its database: **make `sandbox-server` a member of its workspace**
(`OPENSHELL_WORKSPACE`, `default`). A standard user without membership gets
`PERMISSION_DENIED`, and `/health` of `sandbox-server` reports `openshell.status: unavailable`.

```bash
# the subject of sandbox-server (Keycloak id of its service account)
oc extract secret/openshell-sandbox-server-client -n keycloak --keys=subject --to=-
```

Sign in to `https://dashboard-openshell.<domain>` as a member of `equipe-ops`, open
**Workspaces** → `default` → **Members** → **Add member**, paste the subject in
*Principal subject*, role **User**, **Add**.

### Moving from the development gateway (once)

The former release left material that the new one would reuse or keep. Argo CD syncs as soon
as the change reaches the branch it follows, so delete the PKI first (the running development
gateway keeps its mounted copy until it is replaced):

```bash
# before the switch: the certgen hook keeps existing PKI Secrets, so the server certificate would
# lack the Route host (gateway-openshell.<domain>) and keep the old CA
oc delete secret openshell-server-tls openshell-client-tls openshell-jwt-keys -n openshell --ignore-not-found
# after the sync: the SQLite volume of the former StatefulSet and its sandboxes (unknown to the new
# gateway, whose state is in PostgreSQL)
oc delete pvc openshell-data-openshell-0 -n openshell --ignore-not-found
oc get sandboxes.agents.x-k8s.io -n openshell     # delete the ones created before the move
```

The former KEK Secret (`openshell-credential-storage-key-encryption-key`, rendered by the old
chart) is pruned by Argo CD; the new one is `openshell-gateway-kek`. The former copy of the mTLS
client bundle in `multi-agents` is deleted by the PreSync job.

### Images

By digest, from the relatedImages of the `rhods-operator.3.6.0` bundle (`oc get csv
rhods-operator.3.6.0 -n redhat-ods-operator -o json | jq '.spec.relatedImages'`): the digests
of the installer's example configuration are not in `registry.redhat.io`. OAuth2 Proxy: the
installer example's `registry.access.redhat.com/hi/oauth2-proxy` digest (7.15.6).

| Component | Image |
|---|---|
| gateway | `registry.redhat.io/rhoai/odh-openshell-gateway-rhel9@sha256:ef3f5351…` |
| supervisor | `registry.redhat.io/rhoai/odh-openshell-supervisor-rhel9@sha256:be51e891…` |
| sandbox runtime, default sandbox | `registry.redhat.io/rhoai/odh-openshell-sandbox-rhel9@sha256:748ef537…` |
| dashboard | `registry.redhat.io/rhoai/odh-openshell-dashboard-rhel9@sha256:beef1dec…` |

The demo's own images (podman, linux/amd64, private repositories: give the cluster pull
credentials read access): `sandbox-exec-server` is built with the other images of the chart,
under `global.imageTag` (`scripts/build-all.sh --push`) — **rebuild it** for the 0.1.3 SDK;
the sandbox image has its own tag (`mcp.sandbox.env.SANDBOX_IMAGE`):

```bash
podman build --platform linux/amd64 -t quay.io/<your-org>/multi-agents/code-sandbox:v3.5 openshell/sandbox-image
```

### Without Argo CD

Use the OpenShell installer of the OpenShift AI 3.6 docs (*Install the OpenShell gateway and
dashboard*) with the Keycloak clients above, then give `sandbox-server` its settings:
`mcp.sandbox.env.OPENSHELL_OIDC_ISSUER=<issuer>` and a Secret `openshell-sandbox-client` in
`multi-agents` with `ca.crt` (from `openshell/openshell-client-tls`), `client-id` and
`client-secret` (from `keycloak/openshell-sandbox-server-client`).

## Verify

```bash
oc get pods,route -n openshell                                   # gateway, dashboard, certgen done
oc logs -n openshell deploy/openshell --tail=50                 # OIDC, database, no TLS error
oc exec -n multi-agents deploy/sandbox-server -- curl -s localhost:8080/health
#   openshell.status=connected, auth "oidc client credentials (openshell-sandbox-server-openshell)"
```

Optional, from a workstation with the `openshell` CLI 0.1.3 (guide: *Connect the OpenShell CLI to
a gateway*; the gateway CA is the `ca.crt` of `openshell/openshell-client-tls`):

```bash
openshell gateway add --name demo --oidc-issuer https://<keycloak>/realms/sso \
  --oidc-client-id openshell-cli-openshell --oidc-audience openshell-api-openshell \
  https://gateway-openshell.<domain>:443
openshell sandbox list --workspace default
```

Then validate the business, not HTTP codes: in the chat, ask the claims agent for a payout
computation, e.g. *"Sinistre de 4 800 € avec une franchise de 350 € et un plafond de 4 000 € :
quel montant rembourser ?"*. The A2A panel shows the `run_python` tool call and the answer is
4 000 €; its result carries the sandbox name and timings. On the sandbox page of the frontend
(`/demo/*` scenarios) the network and filesystem scenarios are denied, and the supervisor logs
the denied connection. The sandbox appears in the dashboard (workspace `default`).

## Agents in OpenShell sandboxes

`cluster.sandboxAgents: true` (GitOps, with `cluster.sandbox`; chart values
`agents.runtime=openshell` + `openshell.reconciler.enabled`) runs each A2A agent in its own
OpenShell sandbox: **3 agents = 3 sandboxes = 3 policies**, enforced by their supervisors and
listed in the OpenShell dashboard (workspace `agents`) and on AI hub > Agents > Deployments
(project `openshell`, label `openshell.ai/managed-by=openshell`). Off by default.

```
backend ── A2A JSON-RPC + SSE, Authorization: Bearer <JWT-SVID, audience a2a:postal-agent>
   │  URL https://agents--postal-agent.openshell.localhost:8080 (printed by the gateway), sent to
   │  openshell.openshell.svc.cluster.local:8080 with that name as TLS SNI / Host, gateway CA
   ▼
OpenShell gateway ── service forwarding, bearer passthrough (the Authorization header is kept)
   ▼
sandbox postal-agent (workspace agents) = supervisor pod + workload pod (namespace openshell)
   agent on 127.0.0.1:8090; checks the JWT-SVID against the SPIRE OIDC discovery keys (JWKS)
   egress only through the supervisor's proxy, policy openshell/policies/postal-agent-policy.yaml:
     OGX :8321 POST /v1/responses     inspected, enforced (the model and the MCP tools: OGX)
     NeMo :80 POST /v1/checks         inspected, enforced
     MLflow :8443, SPIRE OIDC :443    TLS relayed (tls: skip), the agent verifies the service CA
     anything else                    denied and logged (OCSF "NET:OPEN DENIED")
```

| Piece | Where |
|---|---|
| Policies (Helm templates: hosts of the release, service network in `allowed_ips`) | `openshell/policies/{claims,tenders,postal,science}-agent-policy.yaml`, symlinked in `helm/multi-agents/files/openshell`; the science agent (LangChain, no OGX) is allowed the MaaS gateway (chat completions, `tls: skip`), the in-cluster MCP Gateway (`/mcp`) and PostgreSQL (`protocol: tcp`, its own account, password from Secret `science-db-credentials` through the reconciler) instead of OGX |
| Reconciler: PostSync hook + CronJob (`*/5`), OpenShell Python SDK 0.1.3 of the `sandbox-exec-server` image | `helm/multi-agents/files/openshell/reconcile.py`, `templates/openshell/reconciler.yaml` |
| Its identity: `openshell-automation-openshell` (`openshell-admin`) | `helm/identity` `openshell.automationClient`; PreSync copy (`templates/openshell/client-job.yaml`): Secret `openshell-automation-client` (gateway CA, client credentials, members' subjects), ConfigMap `openshell-gateway-ca` |
| Sandbox runtime of the agents | `agents/shared`: `AGENT_HOST`, `SPIFFE_JWKS_URL`, `MLFLOW_TRACKING_TOKEN`, `SERVICE_CA_B64`, prompt files in the image |
| Backend | `backend/app/services/openshell_services.py` (`OPENSHELL_SERVICE_GATEWAY/_DOMAIN/_CA_FILE`) |
| Kubernetes side | a token Secret per agent ServiceAccount (MLflow RBAC), the injected service CA, NetworkPolicies `openshell-agents-to-ogx` / `-to-multi-agents-guardrails` (the supervisors carry the egress, from namespace `openshell`) |

Each sandbox: the agent image (`global.imageTag`), command `/opt/app-root/bin/python
/opt/app-root/src/agent.py` (the supervisor replaces the image's CMD), the pod's environment plus
`AGENT_HOST=127.0.0.1`, the service URL as public URL, MLflow by its FQDN (a sandbox has no DNS
search domain), `MLFLOW_DISABLE_TELEMETRY`, the SPIRE JWKS URL / issuer / trust domain, the
ServiceAccount token and the service CA (base64: the gateway refuses newlines); restart policy
`always`, the agent's resources, port 8090 exposed with bearer passthrough, labels `app`,
`managed-by`, `agent`, `spec-hash`.

The reconciler (logs: `oc logs -n multi-agents job/openshell-reconciler`, then the CronJob's jobs):

| State | Action |
|---|---|
| workspace `agents` or a member (`sandbox-server` in `default`) missing | created / added |
| sandbox missing | created, waits for Ready |
| `spec-hash` differs (image, command, environment, filesystem / Landlock / process rules) | deleted and created again (about 45 s without the agent) |
| network rules differ | updated live (`UpdateConfig`), no restart |
| Stopped / Error / Completed (a lost pod: node restart, eviction) | started |
| Ready but `/health` unanswered twice, process up for 180 s | stopped and started |
| sandbox labelled by it and no longer desired (agent disabled) | deleted |

Authentication: the gateway does not authenticate service URLs (service routes bypass its OIDC);
bearer passthrough hands the backend's JWT-SVID to the agent, which validates its signature (SPIRE
OIDC keys), audience `a2a:<agent>`, expiry, issuer, trust domain and the caller path
`/ns/multi-agents/sa/backend`. The agent card and `/health` stay public, as in the pods. The
external Route of the gateway (passthrough, SNI `gateway-openshell.<domain>`) does not route these
names: the agents are reachable in the cluster only.

### Measured (OpenShift 4.22, OpenShift AI 3.6.0, OpenShell 0.1.3)

* Sandbox Ready 12-20 s after its creation; `DeleteSandbox` returns after about 30 s.
* A2A through the gateway: SSE events arrive incrementally (text chunks about 0.4 s apart), JWT-SVID
  of the backend accepted, prompts from MLflow (`source: mlflow`), traces in the experiment
  `multi-agent-orchestrator` (`service.name` `postal-agent`), RAG and tracking tools through OGX;
  the claims agent's `run_python` runs in a second sandbox (OGX, MCP Gateway, `sandbox-server`).
* Supervisor log: `HTTP:POST ALLOWED POST http://ogx-service...:8321/v1/responses [policy:ogx
  engine:l7]`; `https://example.com` and the MLflow telemetry host `DENIED` (`policy_dns_ineligible`);
  writing `/opt/app-root`, reading `/var/run/secrets`: permission denied.
* Agent process killed: restarted by OpenShell (restart policy) in about 10 s, same URL. Workload
  pod deleted: the sandbox goes to Stopped and stays there; the reconciler starts it (7 s). Frozen
  process: restarted by the reconciler (17 s). Network rule added: live, policy version +1.

### Enable

1. Build and publish the images of this revision (agents and backend changed): new
   `global.imageTag`, `scripts/build-all.sh --push`.
2. `cluster.sandboxAgents: true` next to `cluster.sandbox: true` (root Application values, or the
   git-ignored `gitops/clusters/<cluster>.yaml`).
3. Argo CD: `identity` creates the automation client and `keycloak/openshell-automation-client`
   (PostSync); `multi-agents` copies it (PreSync), replaces the Agent Sandboxes of the agents by
   the token Secrets, NetworkPolicies and ConfigMaps, and its PostSync job creates the workspace
   `agents` and the three sandboxes; the CronJob keeps them.
4. Check: `oc get sandboxes.agents.x-k8s.io -n openshell -l openshell.ai/sandbox-workspace=agents`
   (three, Ready), `oc logs -n multi-agents job/openshell-reconciler | tail -4` (`in sync`), then
   the business: a chat and a processed case per domain, the A2A panel showing the agent, its
   traces in MLflow, the OpenShell dashboard listing the sandboxes with their policies.

To go back, set `cluster.sandboxAgents: false`: the agents return as Agent Sandboxes; delete
the three sandboxes of the workspace `agents` in the OpenShell dashboard (the reconciler, turned
off with them, no longer prunes). Without Argo CD: create Secret `openshell-automation-client`
(keys `ca.crt`, `client-id`, `client-secret`, `subject-sandbox-server`) and ConfigMap
`openshell-gateway-ca` (`ca.crt`) in the release namespace, then `--set agents.runtime=openshell
--set openshell.reconciler.enabled=true --set openshell.oidcIssuer=<issuer>`.

### Limits of the agent sandboxes

* Not a documented 3.6 procedure: it relies on service forwarding of a remote gateway and on the
  `*.openshell.localhost` name of the gateway certificate (built in). The documented way to give
  service URLs a domain of one's own is a wildcard DNS SAN on the gateway certificate plus
  `OPENSHELL_SERVER_SAN` (a new gateway certificate); reaching the agents from outside the cluster
  would also need a wildcard Route (IngressController `routeAdmission.wildcardPolicy:
  WildcardsAllowed`, a cluster-level decision) or one passthrough Route per agent.
* Anything that reaches the gateway Service on 8080 reaches the agents' A2A endpoint; the agents'
  SPIFFE check is the access control.
* The MLflow token is a long-lived ServiceAccount token, in the sandbox environment: the agent reads
  it (as it reads its pod token today) and the gateway's administrators see it in the sandbox spec.
  An OpenShell provider cannot hold it instead: credential placeholders need TLS inspection, and the
  supervisor's proxy does not trust the service CA (MLflow is relayed). Rotate it by deleting
  Secret `<agent>-token`: the next run recreates the sandbox.
* Create-time labels and annotations stay on the gateway's object: the Kubernetes Sandbox (and the
  AI hub page) shows `agents--<agent>`, without display name or description.
* OpenShell restarts the process only; a lost pod waits for the reconciler (5 min at most). A change
  of image or environment recreates the sandbox (about 45 s without the agent).
* Not tested: a gateway restart with the agents running (the docs say sandboxes go back to
  Provisioning until their supervisors reconnect).

## Limits

* Technology Preview: no production support; keep the Python SDK version equal to the
  gateway version (0.1.3).
* The Keycloak route certificate must be trusted by the default trust stores of the gateway,
  the dashboard and `sandbox-server` (publicly trusted, like the `keycloak-sync` job assumes).
  For a private CA: `server.oidc.caConfigMapName` / `oidc.caConfigMapName` (ConfigMap with
  `ca.crt` in `openshell`) and `SSL_CERT_FILE` on `sandbox-server`.
* The database URI uses `sslmode=require` (encrypted, server certificate not verified): the
  gateway image does not trust the service CA of `rhoai-db`.
* Back up `openshell/openshell-gateway-kek` with the database: provider credentials stored in
  PostgreSQL cannot be decrypted with another key.
* A changed client secret or database URI is read at the next start of the pods that use it.
* One warm sandbox is reused (`SANDBOX_REUSE=true`); a cold sandbox takes a few seconds
  (pod + volume, `WaitForFirstConsumer`).
* UBI `python-3xx` images keep their virtualenv in `/opt/app-root`, outside the policy:
  the sandbox image calls `/usr/bin/python3.12` directly.
* Network rules can change on a running sandbox; filesystem, Landlock and process rules
  are fixed at creation.
