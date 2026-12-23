# multi-agents Helm chart

Deploys the multi-agent decision platform (insurance claims, construction tenders, postal
complaints) on **OpenShift 4.20+ with Red Hat OpenShift AI 3.6** (values-rhoai36.yaml): OGX (Responses API, MCP,
pgvector), Models-as-a-Service (external models), three decoupled A2A agents, seven MCP servers
behind the MCP Gateway, NeMo Guardrails (PII masking, GLiNER for names), MLflow tracing and
Prompt Registry, SPIFFE/SPIRE agent identity, OpenShift login with access profiles.

**Full guide: [RHOAI-3.6-SETUP.md](../../RHOAI-3.6-SETUP.md) (GitOps, [gitops/README.md](../../gitops/README.md));
3.5: [RHOAI-3.5-SETUP.md](../../RHOAI-3.5-SETUP.md).**

## Prerequisites

Operators and DataScienceCluster of the guide (sections 2-5), the platform PostgreSQL of MaaS and
MLflow, the MaaS gateway, and the images in a registry the cluster can pull from. The chart checks
the operator APIs of the enabled features and stops before applying anything when one is missing
(`templates/_validate.tpl`).

## Images

Every image built from this repository uses one tag, `global.imageTag` (the chart release):

```bash
QUAY_REPO=quay.io/<your-org>/multi-agents scripts/build-all.sh --push
```

Leave the `<component>.image.tag` values empty: a pinned tag stays in the release values and
overrides `global.imageTag` on later upgrades (the release notes list them).

## Install

```bash
helm upgrade --install multi-agents helm/multi-agents -n multi-agents --create-namespace \
  -f helm/multi-agents/values-rhoai36.yaml \
  --set global.imageRegistry=quay.io/<your-org>/multi-agents \
  --set models.external.host=<external-maas-host> \
  --set secrets.maasExternalApiKey=<external-maas-api-key> \
  --timeout 30m
```

* The cluster apps domain is read from the cluster; the PostgreSQL, OGX and MinIO passwords are
  generated at the first install and kept on upgrades (a `--set` value replaces them).
* `--timeout 30m`: Helm waits for the hook Jobs (data-init, catalog restart). No `--wait`.
* Profile members and catalog links: `--set-json 'auth.profiles.admin.users=["<user>"]'`,
  `--set rhoaiCatalog.repository.url=https://github.com/<org>/<repo>`.
* Offline rendering: `helm template t helm/multi-agents -f helm/multi-agents/values-rhoai36.yaml
  --set global.skipApiChecks=true --set global.clusterDomain=apps.example.com
  --set models.external.host=maas.example.com --set secrets.maasExternalApiKey=x`.

## Upgrade

```bash
helm upgrade multi-agents helm/multi-agents -n multi-agents \
  -f helm/multi-agents/values-rhoai36.yaml --reset-then-reuse-values --timeout 30m
```

A release installed before `global.imageTag` pins its image tags: clean them once as described in
RHOAI-3.5-SETUP.md, section 7 (*Upgrades*).

## Main values

| Value | Default | Purpose |
|---|---|---|
| `global.imageRegistry` / `global.imageTag` | project registry / release tag | images built from this repository |
| `global.clusterDomain` | `""` (read from the cluster) | routes, MaaS gateway URL |
| `global.namespace` | `""` (release namespace) | namespace of the resources |
| `global.skipApiChecks` | `false` | offline rendering only |
| `models.*` | llama-scout-17b, nomic-embed-text-v1-5 | reasoning, vision, guardrails and embedding models |
| `models.external.host`, `secrets.maasExternalApiKey` | placeholders | external OpenAI-compatible MaaS |
| `models.maas.*` | enabled | cluster MaaS: subscriptions, quotas, API key (renewed when refused) |
| `mcp.<server>.enabled`, `mcp.useMCPServerCR` | true | MCP servers, as `MCPServer` CRs |
| `mcp.sandbox.enabled` | false | `run_python` in OpenShell sandboxes ([openshell/README.md](../../openshell/README.md)) |
| `agents.runtime` | `deployment` (`sandbox` in values-rhoai36) | the agents as Deployments, Agent Sandboxes, or `openshell`: one OpenShell sandbox and policy per agent |
| `openshell.reconciler.*` | disabled | OpenShell reconciler (hook + CronJob): workspace members, the agents' sandboxes with `agents.runtime=openshell` ([openshell/README.md](../../openshell/README.md#agents-in-openshell-sandboxes)) |
| `mcpGateway.*` | enabled | MCP Gateway, its `GatewayClass` when absent |
| `gatewayWatchdog.*` | MCP gateway on, MaaS gateway off | restarts a gateway stuck after a cluster restart |
| `agents.science.*`, `mcp.science/memory`, `science.*` | enabled in values-rhoai36 | science agent (LangGraph), AIMNet2 on KServe, lessons memory |
| `models.maas.extraProviders` | empty | other external MaaS, their models published by the cluster MaaS |
| `networkPolicies.enabled` | true | PostgreSQL and MCP Gateway admit their clients only |
| `postgresql.tls.*`, `postgresql.serverAccounts.*` | TLS required, accounts on | PostgreSQL TLS; one account per MCP server |
| `guardrails.*` | enabled | NeMo Guardrails, Presidio entities, GLiNER |
| `auth.*` | enabled in values-rhoai36 | OpenShift login, access profiles (groups + RBAC) |
| `mlflow.*`, `observability.*`, `rhoaiCatalog.*` | enabled | traces and prompts, Perses dashboard, AI hub catalog |
| `mlflow.skills.*`, `mlflow.mcpRegistry.*` | enabled in values-rhoai36 | skills and MCP Gateway in the MLflow registries (3.6 Technology Preview, job `mlflow-registry-sync`) |
| `evalhub.*` | enabled in values-rhoai36 | EvalHub in this namespace, on-demand MaaS model comparison |
| `dataInit.reembed` | false | recompute every embedding at the next upgrade (once) |
| `minio.route.api.enabled` | false | public S3 API route (the buckets are private) |

Troubleshooting: [docs/troubleshooting.md](../../docs/troubleshooting.md).
