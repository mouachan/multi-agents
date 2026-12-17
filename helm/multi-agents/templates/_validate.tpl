{{/*
Install-time checks, rendered by templates/validate.yaml. They stop helm install / upgrade with
every problem listed, before anything is applied, instead of a half-deployed release:
  - values still empty or REPLACE_* placeholders for the enabled features;
  - the operator APIs of the enabled features (.Capabilities = the API list of the cluster);
  - the namespaces of other components the chart writes into (lookup, cluster access only).
Offline rendering (helm template without a cluster) has no operator API: pass
--set global.skipApiChecks=true, or render against the cluster (--validate, --api-versions).
Argo CD (global.gitops) renders offline too: the API and cluster checks are skipped, the sync
waves of the GitOps applications install the operators first.
helm lint only logs these failures.
*/}}
{{- define "multi-agents.validate" -}}
{{- $v := .Values -}}
{{- $errors := list -}}

{{- /* ---------------------------------------------------------------- values */}}
{{- if not (include "multi-agents.clusterDomain" .) -}}
{{- if $v.global.gitops -}}
{{- $errors = append $errors "global.clusterDomain is required with global.gitops (Argo CD cannot read the cluster): set it in the values of the application" -}}
{{- else -}}
{{- $errors = append $errors "global.clusterDomain is empty and could not be read from the cluster (config.openshift.io Ingress \"cluster\"): --set global.clusterDomain=<apps-domain>" -}}
{{- end -}}
{{- end -}}
{{- $external := or $v.ogx.enabled $v.models.maas.enabled $v.guardrails.enabled -}}
{{- if and $external (include "multi-agents.isPlaceholder" $v.models.external.host) -}}
{{- $errors = append $errors "models.external.host is a placeholder: --set models.external.host=<external-maas-host> (FQDN, used by OGX embeddings, the MaaS ExternalProvider and NeMo)" -}}
{{- end -}}
{{- if and $external $v.secrets.create (not $v.global.gitops) -}}
{{- $key := include "multi-agents.secretValue" (dict "root" $ "name" "secrets.maasExternalApiKey" "value" $v.secrets.maasExternalApiKey "secret" "maas-external-credentials" "key" "api-key") -}}
{{- if include "multi-agents.isPlaceholder" $key -}}
{{- $errors = append $errors "secrets.maasExternalApiKey is a placeholder and no Secret maas-external-credentials holds a key: --set secrets.maasExternalApiKey=<key> at the first install" -}}
{{- end -}}
{{- end -}}
{{- if and $v.mcpGateway.enabled $v.mcpGateway.external.enabled (not $v.auth.enabled) -}}
{{- $errors = append $errors "mcpGateway.external.enabled requires auth.enabled: without it the tools would be reachable from outside the cluster without a token" -}}
{{- end -}}
{{- $sandbox := $v.mcp.sandbox -}}
{{- if and $sandbox.enabled (not (or $sandbox.env.OPENSHELL_OIDC_ISSUER $sandbox.env.OPENSHELL_BEARER_TOKEN $sandbox.env.OPENSHELL_TLS_DIR)) -}}
{{- $errors = append $errors "mcp.sandbox.env.OPENSHELL_OIDC_ISSUER: the Keycloak realm issuer of the OpenShell gateway (https://<keycloak>/realms/<realm>); without it run_python has no identity" -}}
{{- end -}}
{{- if not (has $v.agents.runtime (list "deployment" "sandbox" "openshell")) -}}
{{- $errors = append $errors (printf "agents.runtime %q: deployment, sandbox or openshell" $v.agents.runtime) -}}
{{- end -}}
{{- if and $v.agents.enabled (eq $v.agents.runtime "openshell") (not $v.openshell.reconciler.enabled) -}}
{{- $errors = append $errors "agents.runtime=openshell requires openshell.reconciler.enabled: the reconciler creates the agents' sandboxes" -}}
{{- end -}}
{{- if and $v.openshell.reconciler.enabled (not ($v.openshell.oidcIssuer | default $sandbox.env.OPENSHELL_OIDC_ISSUER)) -}}
{{- $errors = append $errors "openshell.reconciler.enabled: set openshell.oidcIssuer (or mcp.sandbox.env.OPENSHELL_OIDC_ISSUER), the Keycloak realm issuer of the OpenShell gateway" -}}
{{- end -}}
{{- $registry := $v.mcpGateway.external.registry -}}
{{- if and $registry.enabled (not $v.mcpGateway.external.enabled) -}}
{{- $errors = append $errors "mcpGateway.external.registry.enabled requires mcpGateway.external.enabled: its only entry is the external gateway" -}}
{{- end -}}
{{- if and $registry.enabled (gt (len $registry.description) 100) -}}
{{- $errors = append $errors "mcpGateway.external.registry.description: 100 characters at most (MCP server schema)" -}}
{{- end -}}
{{- if and $v.mlflow.mcpRegistry.enabled (not $v.mcpGateway.enabled) -}}
{{- $errors = append $errors "mlflow.mcpRegistry.enabled requires mcpGateway.enabled: its only entry is the MCP Gateway" -}}
{{- end -}}
{{- if and $v.mlflow.mcpRegistry.enabled (not (regexMatch "^[a-zA-Z0-9][a-zA-Z0-9.-]*[a-zA-Z0-9]/[a-zA-Z0-9][a-zA-Z0-9._-]*[a-zA-Z0-9]$" $v.mlflow.mcpRegistry.name)) -}}
{{- $errors = append $errors "mlflow.mcpRegistry.name: <reverse-dns namespace>/<slug>, e.g. multi-agents/mcp-gateway (MLflow MCP server name)" -}}
{{- end -}}
{{- if and $v.evalhub.enabled (not (and $v.postgresql.enabled $v.secrets.create)) -}}
{{- $errors = append $errors "evalhub.enabled requires postgresql.enabled and secrets.create: its database lives in the demo PostgreSQL" -}}
{{- end -}}

{{- /* ---------------------------------------------------------------- operator APIs */}}
{{- if not (or $v.global.skipApiChecks $v.global.gitops) -}}
{{- $required := list (list "route.openshift.io/v1/Route" "OpenShift routes (not an OpenShift cluster? offline render: --set global.skipApiChecks=true)") -}}
{{- if $v.ogx.enabled -}}
{{- $required = append $required (list "ogx.io/v1beta1/OGXServer" "OGX: DataScienceCluster component ogx Managed (ogx.enabled)") -}}
{{- end -}}
{{- if $v.guardrails.enabled -}}
{{- $required = append $required (list "trustyai.opendatahub.io/v1alpha1/NemoGuardrails" "NeMo Guardrails: DataScienceCluster component trustyai Managed (guardrails.enabled)") -}}
{{- end -}}
{{- $mcpServers := false -}}
{{- range $n := splitList " " (include "multi-agents.mcp.serverKeys" .) }}{{ if (index $v.mcp $n).enabled }}{{ $mcpServers = true }}{{ end }}{{ end -}}
{{- if and $mcpServers $v.mcp.useMCPServerCR -}}
{{- $required = append $required (list "mcp.x-k8s.io/v1beta1/MCPServer" "MCP lifecycle operator: DataScienceCluster component mcplifecycleoperator Managed (mcp.useMCPServerCR)") -}}
{{- end -}}
{{- if $v.mcpGateway.enabled -}}
{{- $required = append $required (list "gateway.networking.k8s.io/v1/Gateway" "Gateway API (OpenShift 4.19+) (mcpGateway.enabled)") -}}
{{- $required = append $required (list "mcp.kuadrant.io/v1/MCPGatewayExtension" "Red Hat Connectivity Link 1.5+ (MCP Gateway) (mcpGateway.enabled)") -}}
{{- $required = append $required (list "mcp.kuadrant.io/v1/MCPServerRegistration" "Red Hat Connectivity Link 1.5+ (MCP Gateway) (mcpGateway.enabled)") -}}
{{- if or $v.auth.enabled $v.mcpGateway.rateLimit.enabled $v.mcpGateway.auth.enabled -}}
{{- $required = append $required (list "kuadrant.io/v1/AuthPolicy" "Red Hat Connectivity Link (Kuadrant CR in kuadrant-system) (auth.enabled / mcpGateway.auth / mcpGateway.rateLimit)") -}}
{{- end -}}
{{- end -}}
{{- if $v.auth.enabled -}}
{{- $required = append $required (list "user.openshift.io/v1/Group" "OpenShift groups (auth.enabled)") -}}
{{- end -}}
{{- if $v.models.maas.enabled -}}
{{- range $kind := list "ExternalProvider" "ExternalModel" }}
{{- $required = append $required (list (printf "inference.opendatahub.io/v1alpha1/%s" $kind) "Models-as-a-Service external models: DataScienceCluster aigateway.modelsAsAService Managed (models.maas.enabled)") -}}
{{- end -}}
{{- range $kind := list "MaaSModelRef" "MaaSSubscription" "MaaSAuthPolicy" }}
{{- $required = append $required (list (printf "maas.opendatahub.io/v1alpha1/%s" $kind) "Models-as-a-Service: DataScienceCluster aigateway.modelsAsAService Managed (models.maas.enabled)") -}}
{{- end -}}
{{- end -}}
{{- if $v.evalhub.enabled -}}
{{- $required = append $required (list "trustyai.opendatahub.io/v1/EvalHub" "EvalHub: DataScienceCluster component trustyai Managed, OpenShift AI 3.6 (evalhub.enabled)") -}}
{{- end -}}
{{- if and $v.spiffe.enabled $v.spiffe.clusterSPIFFEID.create -}}
{{- $required = append $required (list "spire.spiffe.io/v1alpha1/ClusterSPIFFEID" "Zero Trust Workload Identity Manager and its SpireServer (spiffe.enabled)") -}}
{{- end -}}
{{- if $v.observability.enabled -}}
{{- $required = append $required (list "perses.dev/v1alpha2/PersesDashboard" "Cluster Observability Operator with DSCI monitoring Managed (observability.enabled)") -}}
{{- end -}}
{{- range $r := $required -}}
{{- if not ($.Capabilities.APIVersions.Has (first $r)) -}}
{{- $errors = append $errors (printf "API %s missing: %s" (first $r) (last $r)) -}}
{{- end -}}
{{- end -}}

{{- /* ------------------------------------------- objects of other components (cluster access) */}}
{{- if include "multi-agents.online" . -}}
{{- $namespaces := dict -}}
{{- if $v.rhoaiCatalog.enabled -}}
{{- $_ := set $namespaces $v.rhoaiCatalog.namespace "AI hub catalog: DataScienceCluster modelregistry Managed, or rhoaiCatalog.enabled=false" -}}
{{- if $v.rhoaiCatalog.playground.enabled -}}
{{- $_ := set $namespaces $v.rhoaiCatalog.playground.namespace "Gen AI playground: RHOAI dashboard, or rhoaiCatalog.playground.enabled=false" -}}
{{- end -}}
{{- end -}}
{{- if $v.observability.enabled -}}
{{- $_ := set $namespaces $v.observability.monitoringNamespace "RHOAI monitoring: DSCI monitoring Managed, or observability.enabled=false" -}}
{{- end -}}
{{- if $v.models.maas.enabled -}}
{{- $_ := set $namespaces $v.models.maas.namespace "Models-as-a-Service subscriptions: aigateway.modelsAsAService Managed, or models.maas.enabled=false" -}}
{{- end -}}
{{- if and $v.gatewayWatchdog.enabled $v.gatewayWatchdog.maasGateway -}}
{{- $_ := set $namespaces $v.gatewayWatchdog.maas.namespace "MaaS gateway watchdog (gatewayWatchdog.maasGateway)" -}}
{{- end -}}
{{- range $name, $why := $namespaces -}}
{{- if not (lookup "v1" "Namespace" "" $name) -}}
{{- $errors = append $errors (printf "namespace %s does not exist: %s" $name $why) -}}
{{- end -}}
{{- end -}}
{{- if $v.spiffe.enabled -}}
{{- if not (lookup "storage.k8s.io/v1" "CSIDriver" "" $v.spiffe.csiDriver) -}}
{{- $errors = append $errors (printf "CSIDriver %s missing: ZTWIM SpiffeCSIDriver \"cluster\" (spiffe.enabled); the agents and the backend would never start" $v.spiffe.csiDriver) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- if $errors -}}
{{- fail (printf "\n\nmulti-agents %s: cannot install the release (templates/_validate.tpl):\n  - %s\n" (toString $v.global.imageTag) (join "\n  - " $errors)) -}}
{{- end -}}
{{- end -}}
