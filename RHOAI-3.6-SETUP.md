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
| OpenShell | Technology Preview (was Developer Preview): Red Hat images, gateway + dashboard Helm releases, OIDC, PostgreSQL | applications `openshell-prereqs`, `openshell`, `openshell-dashboard`; `sandbox-server` with client credentials (section 7) |
| Upgrades | "cannot be paused or rolled back" | every operator Subscription Manual, pinned CSV (`helm/cluster-operators`) |

## 3. Ordering issues handled by the charts

| Symptom | Cause | Handled by |
|---|---|---|
| MaaS or MCP Gateway answers 500 to every call | gateway calls Authorino in clear (TLS EnvoyFilter missing) | Authorino TLS before the gateways; bootstrap annotation |
| MaaS answers 200 without a key | RHCL started before a dependency: Kuadrant `Ready=False reason=MissingDependency`, no policy enforced (3.6 known issue, fail open) | `kuadrant-restart` job, `dependency-watchdog` CronJob, `maas-governance-check` PostSync job (asserts 401) |
| Monitoring CR `ReconcileFailed` ("cert-manager is not available") | OpenTelemetry operator started before cert-manager (every cluster restart) | `dependency-watchdog` deletes its pods |
| MCP Gateway broker not ready, "context deadline exceeded" | restricted MCPServer NetworkPolicies | `spec.network.ingressFrom` |
| Jobs OOMKilled | `oc` discovery cache with the 3.6 CRDs > 256Mi | 512Mi for every job running `oc` |
| Agents answer 401 to the backend ("Rejected JWT-SVID: handshake operation timed out") | ZTWIM 1.2 NetworkPolicies admit only the ingress routers to the SPIRE OIDC discovery provider; the agents read its keys through the Service | NetworkPolicy `spire-oidc-jwks-clients` (`helm/cluster-config`, `spire.jwksClientNamespaces`) |
| A component breaks after a cluster start without any git change | Automatic operator upgrade at the start (ZTWIM 1.1.3 → 1.2.0, COO 1.5.6 → 1.5.7) | every Subscription Manual with a pinned `approvedCSV` |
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
  MCPGatewayExtension, `failMode: deny`, Technology Preview. Per server
  (`mcp.kuadrant.io/guardrails-config-ids` on the registrations of claims, tenders, postal,
  tracking, rag and ocr; none globally; sandbox, generated code, is not checked). The router sends
  the arguments as a `user` message before the server runs and the text of the result as an
  `assistant` message before the agent reads it (indirect prompt injection through documents, OCR,
  RAG chunks), both with the `injection` config: our copy of the preconfigured guardrail adds the
  output rail the preconfigured one lacks (without it, no rail ran on results and every result
  passed unchecked). The classifier (ModernBERT on CPU, about 1 ms per character) reads at most
  `maxWindows` windows of `windowSize` characters (5 x 1000, overlap 200: the first ~4200
  characters of a text, about 4.7 s) because each check waits at most 8 s (a constant of the
  router). Windows stay near 1000 characters: a one-sentence injection is caught in a window of
  ~1100 characters and missed, diluted, in one of ~2100 (the preconfigured guardrail uses 2500).
  The preconfigured actions pass each window in an argument NeMo ignores and classify the whole
  text once per window; ours put the window in the context. A dedicated NeMo server serves the
  gateway (`multi-agents-tool-guardrails`, 3 replicas, CPU requests) so its checks never queue
  behind the PII checks. Each pod loads the classifier on its first check (about 17 s, past the 8
  s): the CronJob `guardrails-warmup` (every 2 minutes) sends one small check per config to each NeMo
  pod started less than 15 minutes ago, so only the tool calls of the first minutes after a restart
  or a rollout can still answer 503 "guardrails check unavailable".
* Tool results: the MCP servers still mask personal data themselves (config `multi-agents`).
* GLiNER (names of people, en/fr/de/es/it/pt, for the `multi-agents` config's "gliner mask pii"
  rails) is served by OpenShift AI: no OpenShift AI runtime serves GLiNER (vLLM lacks the
  architecture, the guardrails detector runtime serves transformers classifiers with another API),
  so a custom ServingRuntime `gliner-runtime` runs the `gliner-server` image (the API NeMo calls,
  `POST /v1/extract`) and the InferenceService `gliner-pii` (Standard mode, CPU, KServe
  authentication off, NetworkPolicy: this namespace only) gets the model files from
  `hf://urchade/gliner_multi_pii-v1:<revision>`; NeMo calls its predictor on port 8080 (KServe
  makes that Service headless); the tokenizer of its encoder still comes from
  Hugging Face at start. The runtime is declared like the ones OpenShift AI ships: a Template
  `gliner-runtime-template` in `redhat-ods-applications` (Settings > Model deployment settings >
  Serving runtime templates), and the ServingRuntime carries the `opendatahub.io/template-name` /
  `template-display-name` annotations the dashboard names it with (without them it shows "Unknown
  Serving Runtime"). The InferenceService uses the hardware profile `cpu-model-serving` of
  `helm/rhoai` (`hardwareProfiles`); odh-model-controller refuses an InferenceService whose profile
  does not exist, and fills only the requests and limits it lacks. A PostSync Job registers the
  model in the Model Registry (AI hub > Models) through the registry route.
  The Models dashboard of OpenShift AI (Observe & monitor > Metrics) reads only vLLM metric names
  (`kserve_vllm:*`, even for its replica count): the server publishes `/metrics` under those exact
  names, every series declared at zero from the start (a replica without traffic still counts)
  (extractions running, waiting, finished, end-to-end latency, label `model_name` = the
  InferenceService name KServe passes as `--served-model-name`), and the runtime's
  `prometheus.io/port` / `path` annotations (in its spec) make odh-model-controller create the metrics
  Service and ServiceMonitor; the token and time-to-first-token panels stay empty.
  `guardrails.gliner.serving: deployment` keeps the former Deployment.
* Traces (Secure > *Monitor NeMo Guardrails performance*): both NeMo servers send OpenTelemetry
  spans (HTTP request, each input and output rail, actions, LLM calls) over OTLP gRPC to the
  collector of OpenShift AI's own monitoring (`data-science-collector`, stored in
  `data-science-tempomonolithic`, namespace `redhat-ods-monitoring`); read them in the console,
  **Observe > Traces** (Cluster Observability Operator plugin from `helm/cluster-config`). Content
  capture is off: NeMo sees the messages before it masks them. With `OTEL_EXPORTER_OTLP_ENDPOINT`
  set, the image's entrypoint runs the server under `opentelemetry-instrument` (HTTP spans); the
  `tracing` section of each config adds the rail spans. NeMo 0.24 to 0.25 (upstream and the
  OpenShift AI 3.6 image) answer 500 to a check in which no rail runs when tracing is on (its
  OpenTelemetry span extractor reads the first activated rail of an empty list): every config that
  receives assistant messages needs an output rail, as `injection` now has. The collector admits
  OTLP only from KServe pods: NetworkPolicy `multi-agents-guardrails-otlp` lets the NeMo pods in
  (`guardrails.tracing` in `helm/multi-agents`).
* Not used: MaaS `AIGuardrail` (3.6 known issue: every ExternalModel request fails with 401/403).

## 4b. Agents as Agent Sandboxes

OpenShift AI 3.6 deploys agents as Agent Sandboxes (`agents.x-k8s.io/v1beta1` `Sandbox`): the
**AI hub > Agents > Deployments** page (agent-ops, Developer Preview) lists the sandboxes labelled
`openshell.ai/managed-by=openshell` and shows their A2A card. With `agents.runtime: sandbox`
(values-rhoai36.yaml) each domain agent is such a Sandbox, with the same pod (SPIFFE, MLflow,
prompts), hardened (non-root, no privilege escalation, read-only root filesystem, all capabilities
dropped, seccomp RuntimeDefault) and a deny-by-default NetworkPolicy: in from the demo namespace
(backend) and the dashboard namespace (A2A card) on 8090, out to the demo namespace (OGX, NeMo),
MLflow (8443) and DNS only. The agent never calls the MCP Gateway or the models itself: OGX does.
The Sandbox controller creates the headless Service `<agent>`: the agent URLs do not change.
Argo CD waits for the Sandbox `Ready` condition (health check in `gitops/apps/files`).

## 4c. Science agent (LangChain / LangGraph)

A chat agent of another framework behind the same A2A contract (`agents/science-agent`): the backend
and the chat do not see the difference. Values: `agents.science`, `mcp.science`, `mcp.memory`,
`science.*` (all enabled in `values-rhoai36.yaml`).

- **Model**: `ChatOpenAI` on the MaaS gateway (`/v1/chat/completions`) with the user's MaaS key (profile
  `research`, its own token quota), not through OGX.
- **Tools**: `langchain-mcp-adapters` on the in-cluster MCP Gateway with the user's token (rights per
  tool, NeMo checks of `memory`): `compute_reaction_barrier` (`science-server`), `search_lessons` and
  `propose_lesson` (`memory-server`). Only the tools of `allowed_tools` are offered.
- **Chemistry**: AIMNet2-rxn served by OpenShift AI (`templates/science/aimnet-kserve.yaml`): custom
  runtime template "AIMNet2 ServingRuntime for KServe", InferenceService `aimnet-rxn` on the hardware
  profile `cpu-model-serving`, weights downloaded by the storage-initializer (never in the image),
  Model Registry entry `aimnet2-rxn`, metrics in the Models dashboard (`kserve_vllm:*`). The whole
  calculation (relaxed scan or NEB) runs in the predictor: `science-server` calls it once.
- **Sessions**: LangGraph `AsyncPostgresSaver`, thread = the chat session id (the backend's, owned by the
  user), schema `science_sessions` owned by its own account; the tables are created by the `science-db`
  PostSync Job (`setup_sessions.py`), never by the agent. Deleting the sandbox keeps the session.
- **Lessons**: table `science_lessons`; `memory-server` has its own account (SELECT, INSERT only). The
  agent's code (not the model) reads the validated lessons before each answer; a proposed lesson is shown
  in the chat with Validate / Reject (backend `/api/v1/lessons`, decision logged on the MLflow trace).
- **Sandbox**: its own OpenShell policy (`openshell/policies/science-agent-policy.yaml`): MaaS gateway,
  MCP Gateway, PostgreSQL (`protocol: tcp`), NeMo, MLflow, SPIRE, nothing else.

## 4d. Data path hardening (network, TLS, database accounts)

- **NetworkPolicies** (`networkPolicies.enabled`): PostgreSQL admits this namespace and the OpenShell
  supervisors (science agent sessions); the MCP Gateway admits this namespace, the OpenShift routers
  (external listener) and the OpenShell supervisors. Nothing else in the cluster reaches them.
- **TLS to PostgreSQL** (`postgresql.tls`): certificate of the OpenShift service CA (Secret
  `postgresql-tls`), every client with `PGSSLMODE=require` (libpq and asyncpg read it; EvalHub's
  `db-url` and the science agent's sessions follow), and `required: true`: `pg_hba` admits the local
  socket and TLS connections only. Check: `pg_stat_ssl` joined to `pg_stat_activity`.
- **One account per MCP server** (`postgresql.serverAccounts`): `mcp_<server>` granted only its
  tables (read; INSERT/UPDATE of the document tables for the OCR), passwords in Secret
  `mcp-db-credentials`, Job `mcp-db-accounts` (Sync wave 2) and init-postgres for an empty
  database. `sandbox-server` and `science-server` have no database credentials. The owner account
  stays with the backend, OGX's own account with OGX.
- Not covered yet: TLS between the other services (a service mesh, to evaluate), image signing and
  verification (`ImagePolicy`), integrity of the model weights.

## 5. Models-as-a-Service

* Gateway `maas-default-gateway` (openshift-ingress, class `openshift-default`), Route
  `maas-gateway-route` → `https://maas.<domain>`.
* Concurrency of the payload-processing ExtProc (Praxis, Technology Preview): 8 requests per
  gateway replica by default, fail closed (500 "ext_proc ... overflow", reported by OGX as a
  provider error). Three agents processing at once plus an EvalHub run exceed it: the tenant
  annotation `maas.opendatahub.io/experimental-extproc-max-requests` raises it to 32
  (`maasGateway.extprocMaxRequests`).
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
  * The Perses datasource `usage-logs-all` can be created before the LokiStack's CA ConfigMap and
    stay Degraded ("No datasource found" on the Usage page): `dependency-watchdog` reconciles it.
  * Check: `count_over_time({model=~".+"}[1h])` by `model, user_id, subscription` in the
    `application` tenant of `data-science-usage-logs-lokistack` (redhat-ods-monitoring).

## 6. MLflow

PostgreSQL (`rhoai-db`) + S3 artifacts on the platform MinIO (`rhoai-objectstore`, bucket `mlflow`,
service-CA TLS, credentials copied to `mlflow-s3-credentials`). `spec.storage` is immutable: an
MLflow CR created with a PVC must be deleted once (Argo CD recreates it; runs, traces and prompts
stay in PostgreSQL, artifacts of the former PVC are lost).

## 7. OpenShell

Technology Preview in 3.6 (OpenShell 0.1.3), not deployed by the OpenShift AI operator: the 3.6
installer creates two Helm releases, which Argo CD deploys here with the installer's values when
`cluster.sandbox` is true — see [openshell/README.md](openshell/README.md).

| Piece | 3.6 install guide | In this repository |
|---|---|---|
| Gateway | chart `oci://ghcr.io/nvidia/openshell/helm-chart` 0.1.3, HTTPS without client certificates, OIDC, Deployment on PostgreSQL, passthrough Route `gateway-<ns>.<domain>` | application `openshell` (wave 3) |
| Dashboard | chart `oci://quay.io/ai-openshell/charts/console` 0.1.5, oauth2-proxy (keycloak-oidc, PKCE S256), edge Route `dashboard-<ns>.<domain>` | application `openshell-dashboard` (wave 3) |
| Images | by digest from `registry.redhat.io` (+ OAuth2 Proxy) | relatedImages of `rhods-operator.3.6.0`: the example configuration's digests are not published |
| Keycloak | realm roles `openshell-admin` / `openshell-user` (`realm_access.roles`), API audience client, confidential dashboard client, public CLI client, audience mappers | `helm/identity` (realm `sso`, teams), plus a client-credentials client for `sandbox-server` |
| PostgreSQL 15+ | provisioned separately, URI in a Secret | `helm/platform-db` (role and database `openshell`), `sslmode=require` |
| Key-encryption key | Secret kept by the chart (`lookup`) | generated once by `helm/openshell` (the chart's `lookup` does not work under Argo CD) |
| Agent Sandbox | Red Hat build, installed beforehand | `helm/cluster-operators`, channel `preview-0.9` |

Phase 1 replaces the former development gateway (upstream chart, unauthenticated callers with the
mTLS client certificate) and keeps `run_python` working: `sandbox-server` uses OAuth client
credentials and trusts the gateway CA only. With `cluster.sandbox` alone, add `sandbox-server` as a
member of the workspace `default` after the first sync (OpenShell dashboard, as a member of
`equipe-ops`).

Phase 2-3, **agents in OpenShell sandboxes** (`cluster.sandboxAgents: true`, off by default; needs
images built from this revision): each domain agent runs in its own OpenShell sandbox of the
workspace `agents`, with its own policy (`openshell/policies/<agent>-agent-policy.yaml`), visible
and enforced by its supervisor, listed in the OpenShell dashboard and on **AI hub > Agents >
Deployments** (project `openshell`). A reconciler of `helm/multi-agents` (PostSync hook and CronJob,
as the Keycloak client `openshell-automation-openshell`, role `openshell-admin`) creates and keeps
them, and makes `sandbox-server` a member of `default` (no manual step). The backend calls each
agent at the service URL the gateway prints, `https://agents--<agent>.openshell.localhost:8080`,
through the gateway Service; the agent checks the backend's JWT-SVID against the SPIRE OIDC keys.
The only cluster-level change: the agents' namespaces may reach the SPIRE OIDC keys
(NetworkPolicy `spire-oidc-jwks-clients`, section 3). Details, the measured behaviour and the limits:
[openshell/README.md](openshell/README.md#agents-in-openshell-sandboxes).

## 8. Skill Registry (Technology Preview)

The decision procedures of the three agents are agent skills: `skills/insurance-claim-decision`,
`skills/tender-bid-decision`, `skills/postal-complaint-decision` (`SKILL.md`, front matter `name` +
`description`, derived from the agents' prompts and the backend's decision values). After each sync
the job `mlflow-registry-sync` registers them **from git** with the bulk registration of the Skill
Registry API (Reference guide, "Skill registration and update endpoints"): source = the repository
and revision Argo CD deploys, subpath `skills/<name>`, digest computed by the job from the same
files. The registry reuses the version whose source and digest match, so a sync without change
creates nothing; a changed `SKILL.md` gets the next version and the alias `production`. The job also
sets the description (the server never reads the content) and the tag `app=multi-agents`.

Shows: AI hub → **Skills** (dashboard flag `skillRegistry`), versions and the `production` alias of
each skill; `skills:/insurance-claim-decision@production` resolves to the version of the git
revision deployed.

```bash
oc logs job/mlflow-registry-sync -n multi-agents | grep skill     # v<n> (digest ...) @production -> v<n>
curl -s -H "Authorization: Bearer $(oc whoami -t)" -H "X-MLflow-Workspace: multi-agents" \
  https://rh-ai.<domain>/mlflow/api/3.0/mlflow/skills | jq '.skills[] | {name, latest_version, aliases}'
```

Change a `SKILL.md`, push, sync: the log shows a new version and the alias moving to it.

## 9. MLflow MCP Registry (Technology Preview)

The same job registers the MCP Gateway (external URL, the one the agents use) as the MCP Registry
entry `multi-agents/mcp-gateway`: description listing the servers, the tools of the catalog list,
version 1.0.0 (a new patch version when the URL, description or tools change), alias `production`
and one access endpoint bound to it. The 3.6 guides describe how the dashboard reads the registry
(only active entries with an access endpoint, first endpoint used, an entry with the same URL as a
config map entry replaces it) but not how to write it: the request shapes are those of the MLflow
3.17 server of OpenShift AI 3.6 (`/api/3.0/mlflow/mcp-servers`), checked on the cluster.

Shows (flags `mcpRegistry`, `genAiMcpRegistryServers`): in the project `multi-agents`, Gen AI studio →
AI asset endpoints → MCP servers lists the gateway with Source **Registered** and Version 1.0.0; the
playground MCP panel shows it in the **Registered** section. The `gen-ai-aa-mcp-servers` entry with
the same URL no longer appears there (it still does in other projects).

```bash
oc logs job/mlflow-registry-sync -n multi-agents | grep mcp      # registered v1.0.0 (24 tools), endpoint created
curl -s -H "Authorization: Bearer $(oc whoami -t)" -H "X-MLflow-Workspace: multi-agents" \
  https://rh-ai.<domain>/mlflow/api/3.0/mlflow/mcp-servers \
  | jq '.mcp_servers[] | {name, status, latest_version, endpoints: [.access_endpoints[].url]}'
```

## 10. EvalHub

EvalHub (TrustyAI operator, `EvalHub` `trustyai.opendatahub.io/v1`) is supported in 3.6 with the
LightEval and Inspect AI providers; the dashboard's Evaluations page needs `disableLMEval: false`
(`helm/rhoai`). The chart deploys a per-tenant instance in `multi-agents` (`tenancy: single`: no
cluster-admin labels, the operator creates the Roles `evalhub-user` / `evalhub-tenant-admin`):

* **Database**: the documented PostgreSQL `db-url` Secret. Simplest path: a database `evalhub` and
  its user in the demo PostgreSQL (same namespace, created by the `init-postgres` job like the OGX
  database), password generated once in `evalhub-db-credentials`. The platform database
  (`rhoai-db`) would need its credentials copied across namespaces.
* **MLflow**: `MLFLOW_TRACKING_URI` is the in-cluster MLflow service, trusted through
  `spec.mlflow.tls.caBundle` = the namespace's `openshift-service-ca.crt`. The 3.6 known issue ("All
  MLflow job submissions fail after EvalHub upgrade": the bundle EvalHub generates lacks the ingress
  CA, x509 errors on the external MLflow route) therefore does not apply. To use the route instead,
  reference a ConfigMap holding the ingress CA (`ca-bundle.crt` of
  `openshift-config-managed/default-ingress-cert`) in `evalhub.mlflow.caBundle` and restart the
  EvalHub pods (the documented workaround).
* **Sample evaluation**, on demand: the suspended CronJob `evalhub-model-comparison` submits one job
  per model (`llama-scout-17b`, `gpt-oss-120b`, through the cluster MaaS gateway with the key in
  `maas-api-key`), LightEval `gsm8k` on 10 problems, both into the MLflow experiment
  `maas-model-comparison`, then waits for the scores.

```bash
oc get evalhub evalhub -n multi-agents -o jsonpath='{.status.phase} {.status.activeProviders}{"\n"}'  # Ready [...]
oc get pods -n multi-agents -l app=eval-hub
curl -s -H "Authorization: Bearer $(oc whoami -t)" -H "X-Tenant: multi-agents" \
  https://$(oc get route evalhub -n multi-agents -o jsonpath='{.spec.host}')/api/v1/evaluations/providers \
  | jq -r '.items[].resource.id'                                 # lighteval, inspect, ...
oc create job --from=cronjob/evalhub-model-comparison evalhub-model-comparison-$(date +%H%M) -n multi-agents
oc logs -f job/evalhub-model-comparison-<hhmm> -n multi-agents  # one line per model: state, score, MLflow link
oc get jobs -n multi-agents -L trustyai.opendatahub.io/evaluation-phase
```

Then compare the two runs: Develop & train → Evaluations (project `multi-agents`), select both
completed runs → **Compare** (embedded MLflow comparison view), or the MLflow experiment
`maas-model-comparison` of the workspace `multi-agents`. Not used: tool-calling benchmarks
generated from MCP servers (SDG Hub notebooks that call the tools, including those that write).

## 11. Verify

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
oc logs job/mlflow-registry-sync -n multi-agents | tail -1                   # Registry sync done: 0 failures
oc get evalhub evalhub -n multi-agents -o jsonpath='{.status.phase}{"\n"}'  # Ready
# with cluster.sandbox: openshell.status connected (OIDC role and workspace membership)
oc exec -n multi-agents deploy/sandbox-server -- curl -s localhost:8080/health
# with cluster.sandboxAgents: three sandboxes Ready, the reconciler in sync
oc get sandboxes.agents.x-k8s.io -n openshell -l openshell.ai/sandbox-workspace=agents
oc logs -n multi-agents job/openshell-reconciler | tail -4
```

Then validate the business, not HTTP codes: process one case per domain (decision and reasoning),
a chat with RAG answers, the traces of the processing in MLflow (experiment
`multi-agent-orchestrator`), the per-user MaaS usage (`authorized_hits` by `user`, `model`,
`subscription` in the Prometheus of the cluster), and with OpenShell a claim payout computed by
`run_python` (openshell/README.md).

## 12. Known limitations

* OGX playground: the MCP URL is the external gateway; the dashboard's connection check may need
  CORS on the gateway (not verified). Gen AI agent profiles reference MCPServers by name (not
  documented in 3.6, not verified).
* MaaS guardrails (`AIGuardrail`) and MCP `spec.gateway` registration: not used (see above).
* The 3.6 install guide examples still show the v2 DSC fields.
* Skill and MCP registries (Technology Preview): the MCP Registry write API is not documented in
  3.6 (shapes taken from the MLflow 3.17 server); skills point to git, so pulling them needs access
  to the repository.
* EvalHub: the LightEval parameter `num_examples` and the `id` field of the job benchmarks follow the
  EvalHub API reference and the dashboard examples (first comparison verified: gsm8k on 10
  examples, llama-scout-17b 1, gpt-oss-120b 0).
* OpenShell: Technology Preview; the PostgreSQL URI does not verify the server certificate
  (`sslmode=require`); without `cluster.sandboxAgents` the workspace membership of `sandbox-server`
  is a manual step and the domain agents run as Agent Sandboxes (section 4b). Agents inside
  OpenShell sandboxes (`cluster.sandboxAgents`) are not a documented 3.6 pattern: they rely on
  service forwarding with bearer passthrough and the built-in `*.openshell.localhost` certificate
  name, and their limits are listed in openshell/README.md.
