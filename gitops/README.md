# GitOps install (OpenShift GitOps)

Everything is deployed by Argo CD from Helm charts of this repository. An app of apps
(`gitops/apps`) creates one Application per chart, in sync waves:

| Wave | Application | Chart | Content |
|---|---|---|---|
| 0 | `cluster-operators` | `helm/cluster-operators` | OLM Subscriptions: Connectivity Link 1.5 (with the MCP Gateway), LWS, Kueue, JobSet, ZTWIM, OpenTelemetry, Tempo, Cluster Observability, OpenShift AI (`cluster.rhoaiChannel`). OpenShift AI and RHCL upgrade only when their `approvedCSV` changes (Manual approval) |
| 1 | `cluster-config` | `helm/cluster-config` | Kuadrant (observability, Authorino TLS), LWS/JobSet instances, GatewayClass `openshift-default`, user workload monitoring, SPIRE, watchdog of the operators that start before a dependency |
| 1 | `platform-db` | `helm/platform-db` | PostgreSQL of the MaaS, MLflow, the Model Registry and the OpenShell gateway (`cluster.sandbox`), S3 store of the MLflow artifacts (TLS, generated credentials) |
| 1 | `identity` | `helm/identity` | Keycloak roles of the OpenShift client in the `groups` claim, teams and demo users seeded once, OAuth `claims.groups`, cluster-admin for the role `cluster-admins`; with `cluster.sandbox` the OpenShell realm roles and OIDC clients |
| 2 | `openshell-prereqs` | `helm/openshell` | OpenShell (`cluster.sandbox`): namespace `openshell`, credential key-encryption key, database URI and dashboard OIDC Secrets (generated or copied in the cluster) |
| 2 | `rhoai` | `helm/rhoai` | DSCInitialization, DataScienceCluster (v3), `Auth` (dashboard admins = role `cluster-admins`), MaaS gateway (Route mode) and its governance check, MaaS usage metering, MLflow, Model Registry, dashboard |
| 3 | `openshell` | OpenShell gateway chart 0.1.3 (OCI, `ghcr.io/nvidia/openshell`) | OpenShell gateway of OpenShift AI 3.6 (Technology Preview, Red Hat images): Keycloak OIDC, PostgreSQL, passthrough Route `gateway-openshell.<domain>` (`cluster.sandbox`; Agent Sandbox operator in wave 0) |
| 3 | `openshell-dashboard` | OpenShell console chart 0.1.5 (OCI, `quay.io/ai-openshell/charts`) | OpenShell dashboard (OIDC sign-in), edge Route `dashboard-openshell.<domain>` (`cluster.sandbox`) |
| 3 | `multi-agents` | `helm/multi-agents` | The demo (`global.gitops`, groups from Keycloak, MaaS subscriptions; with `cluster.sandbox` the gateway CA and the OIDC client credentials of `sandbox-server` copied in) |

The root Application also manages Argo CD's own settings (cluster-admin of its controller, health of
Applications) and the OCI Helm repositories of chart sources (`gitops/apps/templates`).

Keycloak is the only source of roles: OpenShift syncs the user's groups from the `groups` claim at
each login; cluster-admin, the agents (RBAC per profile group) and the MaaS subscriptions refer to
these groups. No secret, password or cluster URL is committed: passwords are generated in the
cluster, the cluster-specific values live in the root Application.

## Bootstrap (once per cluster)

```bash
# 1. OpenShift GitOps, then the rights and the Application health check of its default instance
oc apply -f gitops/bootstrap/openshift-gitops.yaml
oc wait argocd/openshift-gitops -n openshift-gitops --for=jsonpath='{.status.phase}'=Available --timeout=15m
oc apply -f gitops/bootstrap/argocd.yaml
oc patch argocd openshift-gitops -n openshift-gitops --type=merge --patch-file gitops/apps/files/argocd-health.yaml

# 2. Secrets that come from outside (never in git)
#    - key of the external MaaS (from the git-ignored .env), for the demo
oc create namespace multi-agents
oc create secret generic maas-external-credentials -n multi-agents --from-literal=api-key="$MAAS_API_KEY"
#    - optional: chosen passwords of some Keycloak users (others are generated)
oc create secret generic identity-initial-passwords -n keycloak --from-literal=<username>='<password>'

# 3. The root Application, with the cluster-specific values
cp gitops/clusters/cluster.yaml.template gitops/clusters/<cluster>.yaml     # git-ignored; fill it
helm template apps gitops/apps -f gitops/clusters/<cluster>.yaml --set root=true \
  --show-only templates/root.yaml | oc apply -f -
```

Generated passwords of the Keycloak users (a cluster-admin can read them):

```bash
oc extract secret/keycloak-demo-users -n keycloak --to=-
```

OpenShell (`cluster.sandbox: true`) needs no secret from outside: Keycloak clients, database
password, key-encryption key and gateway PKI are created in the cluster. One manual step remains
(OpenShell keeps it in its database): add `sandbox-server` to its workspace, see
[openshell/README.md](../openshell/README.md).

## Day 2

* Change a chart or a value in git: Argo CD syncs it (automated, self-heal).
* Turn on OpenShell (Technology Preview): `cluster.sandbox: true` — Agent Sandbox operator,
  gateway, dashboard and `run_python`; images from `registry.redhat.io` (the cluster pull secret).
  Then the workspace membership of `sandbox-server` ([openshell/README.md](../openshell/README.md)).
* Run the agents in OpenShell sandboxes (Technology Preview, images of a release that has it):
  `cluster.sandboxAgents: true` with `cluster.sandbox: true` — automation client, reconciler
  (which also does the membership above), one sandbox and policy per agent
  ([openshell/README.md](../openshell/README.md#agents-in-openshell-sandboxes)).
* Change a cluster-specific value (e.g. turn on OpenShift AI once its channel is known): edit
  `gitops/clusters/<cluster>.yaml` and apply the root Application again (step 3).
* Upgrade an operator: every Subscription is Manual (an Automatic upgrade at a cluster start
  broke the agents once). Set the next CSV of the channel (`oc get packagemanifest <package> -o
  yaml`, one version at a time) in `cluster.rhoaiCSV` (root Application, OpenShift AI) or
  `operators.<name>.approvedCSV` (`helm/cluster-operators`); the `installplan-approval` job
  approves the InstallPlan of that CSV only. Read the release notes first: an operator upgrade
  cannot be paused or rolled back.
* Give someone a profile: in Keycloak (realm `sso`, admin console), put the user in a team that has
  the role, or give the team the role (client roles of the OpenShift client); the user gets the
  rights (cluster-admin, agents, MaaS models and quota) at the next login.
* A new role: in `helm/identity/values.yaml` (`roles`) and its rights in the chart that grants
  them (`helm/multi-agents` `auth.profiles`, `helm/identity` `clusterRoleBindings`).
