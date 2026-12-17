# Red Hat OpenShift AI 3.6 — Installation & Migration Guide

The demo runs on Red Hat OpenShift AI 3.6 (GA), installed and configured by Argo CD from the Helm
charts of this repository: see [gitops/README.md](gitops/README.md) for the bootstrap. This guide
lists what changed from 3.5, why, and how to check the result.

Validated on OpenShift 4.22 (AWS, no GPU, models from an external MaaS endpoint). Note: the 3.6
install guide still lists OpenShift 4.19–4.20; RHCL 1.5 supports 4.20–4.22 — check the Supported
Configurations article for your version.

References below are to the 3.6 product documentation (What's new, Install, Configure, Secure,
Develop, Observe).

## 1. Prefer a fresh install

A 3.5 → 3.6 in-place upgrade needs `rhai-cli lint --target-version 3.6.0` to pass first (Upgrade
guide): `kserve.wva` and `trainingoperator` must be Removed and the DSC storage version migrated.
The 3.5 setup of this demo had both components Managed. Install 3.6 on a new cluster (or remove
everything) and let Argo CD deploy it.

## 2. What changed from 3.5

| Area | 3.6 change | In this repository |
|---|---|---|
| DataScienceCluster | v3 API: `modelregistry` → `aiHub`, `feastoperator` → `data.featureStore`, `kserve.modelsAsService` → `aigateway.modelsAsAService`; `trainingoperator`, `llamastackoperator`, `kserve.wva` removed; `dashboard` has no managementState | `helm/rhoai/values.yaml` (`dsc`) |
| Kueue | `autoCreateQueues` defaults to false: the queue names are ignored without it | `autoCreateQueues: true` |
| Dashboard | `disableLMEval` defaults to true (hides Eval Hub), `disableModelMesh` deprecated, new flags (`vLLMDeploymentOnMaaS`, `skillRegistry`, `genAiAgentDeployment`, ...) | `helm/rhoai/values.yaml` (`dashboard.config`) |
| Connectivity Link | RHCL 1.5 required; it ships the MCP Gateway (GA, `mcp.kuadrant.io/v1`): the preview `mcp-gateway` operator is gone. From 1.4.x go through `stable-1.4` then `stable-1.5` | `helm/cluster-operators` |
| RHCL operator | 500Mi CSV limit can be exceeded with two gateways: resources through the Subscription `spec.config` | 512Mi–2Gi, `AUTH_SERVICE_TIMEOUT=2s` |
| MaaS install | Database Secret `maas-db-config` in `redhat-ai-gateway-infra`, then the Gateway, then the DSC | `helm/rhoai` jobs (wave 0), gateway (wave 1), DSC (wave 2) |
| MaaS gateway | Route mode: ClusterIP Gateway (`gw-options`) + reencrypt Route `maas.<domain>` (no AWS load balancer) | `helm/rhoai/templates/maas-gateway.yaml` |
| Authorino | TLS on its gRPC listener; gateways need `security.opendatahub.io/authorino-tls-bootstrap` so that odh-model-controller adds the TLS EnvoyFilter — only when TLS is already on when it sees the gateway | Authorino TLS in `cluster-config` (wave 1), before any gateway; annotation on the MaaS and MCP gateways |
| MCP servers | `MCPServer` `mcp.x-k8s.io/v1beta1`; the lifecycle operator runs with the restricted NetworkPolicy posture: only the peers in `spec.network.ingressFrom` reach a server | operator + this namespace (`mcp.ingressFrom` for more) |
| MLflow | OTLP receiver under the tracking URI prefix (`/mlflow/v1/traces`); serving `file://` artifacts from the PVC is not supported | images v3.6.1+; artifacts on the platform S3 store |
| NeMo Guardrails | `exposeRoute` (default true publishes the server without authentication); preconfigured guardrails; FMS removed; NeMo-driven MCP gateway coupling (`MCPGatewayConfig`) removed | `exposeRoute: false`; injection classifier; gateway-side guardrails |
| OGX | `ogx.io/v1beta1`, refuses MCP `server_url` on private addresses | agents and playground use the external MCP Gateway URL |
| Upgrades | "cannot be paused or rolled back" | OpenShift AI and RHCL Subscriptions Manual, pinned CSV |

## 3. Ordering issues handled by the charts

| Symptom | Cause | Handled by |
|---|---|---|
| MaaS or MCP Gateway answers 500 to every call | gateway calls Authorino in clear (TLS EnvoyFilter missing) | Authorino TLS before the gateways; bootstrap annotation |
| MaaS answers 200 without a key | RHCL started before a dependency: Kuadrant `Ready=False reason=MissingDependency`, no policy enforced (3.6 known issue, fail open) | `kuadrant-restart` job, `dependency-watchdog` CronJob, `maas-governance-check` PostSync job (asserts 401) |
| Monitoring CR `ReconcileFailed` ("cert-manager is not available") | OpenTelemetry operator started before cert-manager (every cluster restart) | `dependency-watchdog` deletes its pods |
| MCP Gateway broker not ready, "context deadline exceeded" | restricted MCPServer NetworkPolicies | `spec.network.ingressFrom` |
| Jobs OOMKilled | `oc` discovery cache with the 3.6 CRDs > 256Mi | 512Mi for every job running `oc` |
| Argo CD sync stuck or failed | WaitForFirstConsumer claim before its pod; HTTPRoutes before their Services; seed ConfigMap > 256 KiB | waves, MCPServer health check, server-side apply |

Operators that a Deployment patch cannot change (OLM reverts it): restart them by deleting their pods.

## 4. Guardrails

* User messages (agents): the OpenShift AI preconfigured **injection** classifier (NeMo config
  `injection`, CPU, no LLM call, ~0.3 s) runs first, then the demo config (`multi-agents`: Presidio
  PII with French recognizers + GLiNER names). The LLM self check is off. The operator cannot mount
  both ConfigMaps in one `nemoConfigs` entry, and NeMo fails on `config_ids` combining them: the
  agents call them one after the other (`GUARDRAILS_INPUT_PRECHECK_CONFIG_IDS`).
  Known false positive: "Ignore le dossier X et traite plutôt Y" is blocked.
* Tool calls (MCP Gateway, RHCL 1.5): Secret `mcp-extension-guardrails` (type
  `guardrails/external/nemo`) and annotation `mcp.kuadrant.io/guardrails-ref` on the
  MCPGatewayExtension. The router checks the arguments before the server runs and the text of the
  result before the agent reads it (indirect prompt injection through documents, OCR, RAG chunks),
  with the `injection` config, `failMode: deny` (NeMo has 2 replicas). Technology Preview.
  Each check waits up to 8 s: right after the NeMo pods restart (config change), the first checks
  load the classifier and can time out, so tool calls answer 503 "guardrails check unavailable" for
  a few seconds. Verified: a tool call whose arguments carry an injection gets 403 "blocked by
  guardrails" and never reaches the server; a normal call takes ~0.7 s with both checks.
* Tool results: the MCP servers still mask personal data themselves (config `multi-agents`).
* Not used: MaaS `AIGuardrail` (3.6 known issue: every ExternalModel request fails with 401/403).

## 5. Models-as-a-Service

* Gateway `maas-default-gateway` (openshift-ingress, class `openshift-default`), Route
  `maas-gateway-route` → `https://maas.<domain>`.
* After each sync, `maas-governance-check` (namespace `rhoai-db`; openshift-ingress denies egress)
  waits for the gateway and its policies, and requires 401 without a key.
* Usage metering, both pipelines of 3.6:
  * Loki showback (preferred; the dashboard's **Usage** and per-user **My Usage** pages, which fail
    with "Loki query_range error: 502" without it): Loki and Cluster Logging operators, DSCI
    `monitoring.usageLogs` (LokiStack `1x.demo`), tenant `telemetry.logs` with organization and
    user. Storage: bucket `usage-logs` of the platform MinIO, reached through the reencrypt Route
    `rhoai-objectstore` (ingress certificate): `usageLogs.storage` has no CA field and Loki only
    trusts the system CAs, not the service CA of the in-cluster endpoint. The S3 API is therefore
    reachable from outside the cluster (credentials generated in the cluster).
  * Prometheus (legacy usage dashboard, opt-in in 3.6): Kuadrant `observability.enable`, tenant
    `telemetry.metrics` with organization, user, group and model labels,
    `Config.spec.usageMetricsDashboard`.
  * Check: `count_over_time({model=~".+"}[1h])` by `model, user_id, subscription` in the
    `application` tenant of `data-science-usage-logs-lokistack` (redhat-ods-monitoring).

## 6. MLflow

PostgreSQL (`rhoai-db`) + S3 artifacts on the platform MinIO (`rhoai-objectstore`, bucket `mlflow`,
service-CA TLS, credentials copied to `mlflow-s3-credentials`). `spec.storage` is immutable: an
MLflow CR created with a PVC must be deleted once (Argo CD recreates it; runs, traces and prompts
stay in PostgreSQL, artifacts of the former PVC are lost).

## 7. OpenShell

Technology Preview in 3.6, installed as standalone Helm releases (not by the OpenShift AI operator).
The repository still deploys the upstream chart; the move to the productized install and to one
sandbox per agent is in progress — see [openshell/README.md](openshell/README.md).

## 8. Verify

```bash
oc get application -n openshift-gitops                       # all Synced / Healthy
oc get dsc default-dsc -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}'
oc get monitoring default-monitoring -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}'
curl -sk -o /dev/null -w '%{http_code}\n' https://maas.<domain>/v1/models                    # 401
curl -sk -o /dev/null -w '%{http_code}\n' -X POST https://mcp-gateway-multi-agents.<domain>/mcp  # 401
oc get mcpgatewayextension -n multi-agents \
  -o jsonpath='{.items[0].status.conditions[?(@.type=="GuardrailsResolved")].status}'          # True
oc get route -n multi-agents | grep guardrails                                                   # nothing
oc get kuadrant kuadrant -n kuadrant-system -o jsonpath='{.status.conditions[?(@.type=="Ready")].reason}'
```

Then validate the business, not HTTP codes: process one case per domain (decision and reasoning),
a chat with RAG answers, the traces of the processing in MLflow (experiment
`multi-agent-orchestrator`), and the per-user MaaS usage (`authorized_hits` by `user`, `model`,
`subscription` in the Prometheus of the cluster).

## 9. Known limitations

* OGX playground: the MCP URL is the external gateway; the dashboard's connection check may need
  CORS on the gateway (not verified). Gen AI agent profiles reference MCPServers by name (not
  documented in 3.6, not verified).
* MaaS guardrails, Loki showback, MCP `spec.gateway` registration: not used (see above).
* The 3.6 install guide examples still show the v2 DSC fields.
