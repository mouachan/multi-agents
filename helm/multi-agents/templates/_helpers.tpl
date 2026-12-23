{{/*
Expand the name of the chart.
*/}}
{{- define "multi-agents.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "multi-agents.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Create chart name and version as used by the chart label.
*/}}
{{- define "multi-agents.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "multi-agents.labels" -}}
helm.sh/chart: {{ include "multi-agents.chart" . }}
{{ include "multi-agents.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels
*/}}
{{- define "multi-agents.selectorLabels" -}}
app.kubernetes.io/name: {{ include "multi-agents.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/* =========================================================================
Render cache: values computed once per render (cluster lookups, generated passwords) so that every
template, and the checksums of the workloads, see the same value. Lives in .Values for the render
only (Helm stores the user-supplied values, not this map).
Usage: include "multi-agents.cache.init" . then (get .Values "_rendered")
========================================================================= */}}
{{- define "multi-agents.cache.init" -}}
{{- if not (hasKey .Values "_rendered") }}{{ $_ := set .Values "_rendered" dict }}{{ end -}}
{{- end -}}

{{/* "true" when the render can read the cluster (install, upgrade, --dry-run=server); empty for
     helm template / helm lint / Argo CD, where lookup returns nothing */}}
{{- define "multi-agents.online" -}}
{{- include "multi-agents.cache.init" . -}}
{{- $cache := get .Values "_rendered" -}}
{{- if not (hasKey $cache "online") -}}
{{- $_ := set $cache "online" (ternary "true" "" (not (empty (lookup "v1" "Namespace" "" "default")))) -}}
{{- end -}}
{{- get $cache "online" -}}
{{- end -}}

{{/* "true" when a value is empty or still a REPLACE_* placeholder */}}
{{- define "multi-agents.isPlaceholder" -}}
{{- $v := toString (. | default "") -}}
{{- if or (not $v) (hasPrefix "REPLACE" $v) -}}true{{- end -}}
{{- end -}}

{{/*
Cluster apps domain: global.clusterDomain, or the cluster's own (config.openshift.io Ingress
"cluster", .spec.domain) when left empty. Empty when it cannot be read (offline render):
templates/_validate.tpl stops the install then.
*/}}
{{- define "multi-agents.clusterDomain" -}}
{{- include "multi-agents.cache.init" . -}}
{{- $cache := get .Values "_rendered" -}}
{{- if not (hasKey $cache "clusterDomain") -}}
{{- $d := toString (.Values.global.clusterDomain | default "") -}}
{{- if and (include "multi-agents.isPlaceholder" $d) (.Capabilities.APIVersions.Has "config.openshift.io/v1") -}}
{{- $d = dig "spec" "domain" "" (lookup "config.openshift.io/v1" "Ingress" "" "cluster") -}}
{{- end -}}
{{- if include "multi-agents.isPlaceholder" $d }}{{ $d = "" }}{{ end -}}
{{- $_ := set $cache "clusterDomain" $d -}}
{{- end -}}
{{- get $cache "clusterDomain" -}}
{{- end }}

{{/*
A2A URL of a domain agent (dict: root, name = claims|tenders|postal): its Service in the namespace, or
with agents.runtime=openshell the service URL of its OpenShell sandbox, as the gateway prints it
(https://<workspace>--<name>-agent.<serviceDomain>:<servicePort>, templates/openshell/reconciler.yaml)
*/}}
{{- define "multi-agents.agent.url" -}}
{{- $v := .root.Values -}}
{{- if eq $v.agents.runtime "openshell" -}}
https://{{ $v.agents.openshell.workspace }}--{{ .name }}-agent.{{ $v.openshell.gateway.serviceDomain }}:{{ $v.openshell.gateway.servicePort }}
{{- else -}}
http://{{ .name }}-agent.{{ include "multi-agents.namespace" .root }}.svc.cluster.local:8090
{{- end -}}
{{- end }}

{{/*
An in-cluster endpoint for an OpenShell policy (JSON {host, port, url}): a sandbox resolves exact names
only (no DNS search domain), so a "<svc>.<ns>.svc" host gets ".cluster.local"
*/}}
{{- define "multi-agents.openshell.endpoint" -}}
{{- $u := urlParse . -}}
{{- $host := regexReplaceAll ":[0-9]+$" $u.host "" -}}
{{- if hasSuffix ".svc" $host }}{{ $host = printf "%s.cluster.local" $host }}{{ end -}}
{{- $port := ternary "443" "80" (eq $u.scheme "https") -}}
{{- if regexMatch ":[0-9]+$" $u.host }}{{ $port = regexFind "[0-9]+$" $u.host }}{{ end -}}
{{- dict "host" $host "port" (atoi $port) "url" (printf "%s://%s:%s%s" $u.scheme $host $port $u.path) | toJson -}}
{{- end }}

{{/*
Namespace of the resources: global.namespace, or the release namespace (helm -n) when empty
*/}}
{{- define "multi-agents.namespace" -}}
{{- .Values.global.namespace | default .Release.Namespace }}
{{- end }}

{{/*
Get image registry
*/}}
{{- define "multi-agents.imageRegistry" -}}
{{- .Values.global.imageRegistry }}
{{- end }}

{{/*
Image of a component built from this repository: <registry>/<repository>:<tag>. The tag defaults to
global.imageTag (one tag per release, scripts/build-all.sh); image.tag pins one component and
image.registry moves it to another registry.
Usage: include "multi-agents.image" (dict "root" $ "image" .Values.backend.image)
*/}}
{{- define "multi-agents.image" -}}
{{- $root := .root -}}
{{- $tag := toString (.image.tag | default $root.Values.global.imageTag | default "") -}}
{{- if not $tag }}{{ fail (printf "no tag for image %s: set global.imageTag" .image.repository) }}{{ end -}}
{{- printf "%s/%s:%s" (.image.registry | default (include "multi-agents.imageRegistry" $root)) .image.repository $tag -}}
{{- end }}

{{/* Images built from this repository, by values path (JSON): NOTES.txt lists the pinned ones */}}
{{- define "multi-agents.componentImages" -}}
{{- $m := dict "backend.image" .Values.backend.image "frontend.image" .Values.frontend.image
      "dataInit.image" .Values.dataInit.image "guardrails.gliner.image" .Values.guardrails.gliner.image -}}
{{- range $n := splitList " " (include "multi-agents.mcp.serverKeys" .) }}{{ $_ := set $m (printf "mcp.%s.image" $n) (index $.Values.mcp $n).image }}{{ end -}}
{{- range $n := splitList " " (include "multi-agents.agentNames" .) }}{{ $_ := set $m (printf "agents.%s.image" $n) (index $.Values.agents $n).image }}{{ end -}}
{{- $_ := set $m "science.aimnet.image" .Values.science.aimnet.image -}}
{{- toJson $m -}}
{{- end }}

{{/* The A2A agents (agents.<name>, each deployed as <name>-agent when agents.<name>.enabled) */}}
{{- define "multi-agents.agentNames" -}}
claims tenders postal science
{{- end -}}

{{/* =========================================================================
Secret values owned by the chart. The value given at install (--set) wins; a value left empty or as
a REPLACE_* placeholder keeps the one already in the cluster Secret (lookup), so an upgrade never
changes a password the database was initialised with; otherwise (first install) a random one is
generated when "generate" is true. Without cluster access (helm template, Argo CD) the existing
Secret cannot be read: generating would change the password at every render, so the install stops
unless global.skipApiChecks (offline rendering) is set.
Usage: include "multi-agents.secretValue" (dict "root" $ "name" "secrets.postgresPassword"
         "value" .Values.secrets.postgresPassword "secret" "postgresql-secret" "key" "POSTGRES_PASSWORD" "generate" true)
========================================================================= */}}
{{- define "multi-agents.secretValue" -}}
{{- $root := .root -}}
{{- if not (include "multi-agents.isPlaceholder" .value) -}}
{{- toString .value -}}
{{- else -}}
{{- include "multi-agents.cache.init" $root -}}
{{- $cache := get $root.Values "_rendered" -}}
{{- $id := printf "secret/%s/%s" .secret .key -}}
{{- if not (hasKey $cache $id) -}}
{{- $found := "" -}}
{{- $existing := lookup "v1" "Secret" (include "multi-agents.namespace" $root) .secret -}}
{{- if $existing }}{{ if hasKey ($existing.data | default dict) .key }}{{ $found = index $existing.data .key | b64dec }}{{ end }}{{ end -}}
{{- if and (not $found) .generate -}}
{{- if not (or (include "multi-agents.online" $root) $root.Values.global.skipApiChecks) -}}
{{- fail (printf "%s is not set and the existing Secret %s cannot be read (no cluster access: helm template, Argo CD). Pass it explicitly (a generated one would change at every render), or --set global.skipApiChecks=true for an offline render." .name .secret) -}}
{{- end -}}
{{- $found = randAlphaNum 24 -}}
{{- end -}}
{{- $_ := set $cache $id $found -}}
{{- end -}}
{{- get $cache $id -}}
{{- end -}}
{{- end }}

{{/*
Checksum of chart templates (Secrets, ConfigMaps) a workload reads: a change rolls its pods.
With global.gitops the Secrets with generated values are not rendered (secrets-init creates them):
the checksum only covers values from git, identical at every Argo CD sync.
Usage: include "multi-agents.checksum" (list $ "/postgresql/secret.yaml" "/minio/secret.yaml")
*/}}
{{- define "multi-agents.checksum" -}}
{{- $root := first . -}}
{{- $out := "" -}}
{{- range rest . }}{{ $out = print $out (include (print $root.Template.BasePath .) $root) }}{{ end -}}
{{- $out | sha256sum | trunc 16 -}}
{{- end }}

{{/* multi-arch nodeAffinity */}}
{{- define "multiarch_node_affinity" -}}
nodeAffinity:
  requiredDuringSchedulingIgnoredDuringExecution:
    nodeSelectorTerms:
      - matchExpressions:
          - key: kubernetes.io/arch
            operator: In
            values:
              - amd64
              - arm64
{{- end -}}

{{/* WARNING: valueFrom secrets isn't CIS compliant */}}
{{/* should export env vars from a script within container, as done with postgres */}}
{{/* TLS mode of the PostgreSQL clients (libpq, asyncpg read PGSSLMODE) */}}
{{- define "postgres.sslEnv" -}}
{{- if and .Values.postgresql.enabled .Values.postgresql.tls.enabled -}}
- name: PGSSLMODE
  value: {{ .Values.postgresql.tls.sslmode | quote }}
{{- end -}}
{{- end -}}

{{- define "postgres.env" -}}
- name: POSTGRES_DATABASE
  valueFrom:
    secretKeyRef:
      name: {{ quote .Values.postgresql.auth.existingSecret }}
      key: {{ quote .Values.postgresql.auth.secretKeys.databaseKey }}
- name: POSTGRES_HOST
  value: postgresql
- name: POSTGRES_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ quote .Values.postgresql.auth.existingSecret }}
      key: {{ quote .Values.postgresql.auth.secretKeys.userPasswordKey }}
- name: POSTGRES_PORT
  value: "5432"
- name: POSTGRES_USER
  valueFrom:
    secretKeyRef:
      name: {{ quote .Values.postgresql.auth.existingSecret }}
      key: {{ quote .Values.postgresql.auth.secretKeys.userNameKey }}
{{ include "postgres.sslEnv" . }}
{{- end }}

{{/* =========================================================================
OGX (RHOAI 3.5, formerly LlamaStack) — OGXServer Service is <name>-service:8321
========================================================================= */}}
{{- define "multi-agents.ogx.endpoint" -}}
http://{{ .Values.ogx.name }}-service.{{ include "multi-agents.namespace" . }}.svc.cluster.local:8321
{{- end -}}

{{/*
OGX model identifiers: OGX 1.2 registers every model as "<provider_id>/<model_id>"
(see templates/ogx/configmap.yaml). Chat models use provider "maas", embeddings "maas-direct".
Usage: include "multi-agents.ogx.chatModel" .Values.models.reasoning
*/}}
{{- define "multi-agents.ogx.chatModel" -}}
maas/{{ . }}
{{- end -}}

{{- define "multi-agents.ogx.embeddingModel" -}}
maas-direct/{{ .Values.models.embedding }}
{{- end -}}

{{/* Cluster MaaS gateway (OpenAI-compatible, body-based routing on "model") */}}
{{- define "multi-agents.maas.gatewayUrl" -}}
{{- .Values.models.maas.gatewayUrl | default (printf "https://maas.%s/v1" (include "multi-agents.clusterDomain" .)) -}}
{{- end -}}

{{/* External MaaS (direct) */}}
{{- define "multi-agents.maas.externalUrl" -}}
https://{{ .Values.models.external.host }}/v1
{{- end -}}

{{/* Base URL used for chat models (cluster MaaS when enabled, external otherwise) */}}
{{- define "multi-agents.maas.chatUrl" -}}
{{- if .Values.models.maas.enabled -}}
{{ include "multi-agents.maas.gatewayUrl" . }}
{{- else -}}
{{ include "multi-agents.maas.externalUrl" . }}
{{- end -}}
{{- end -}}

{{/* The agents call the chat models as the end user: the backend mints the user's MaaS API key on the
     subscription of their profile, OGX calls the cluster MaaS with it (the profile's quota, the usage
     per person). Only with authentication and the cluster MaaS (the key never goes to the external
     provider). */}}
{{- define "multi-agents.maas.asUser" -}}
{{- if and .Values.auth.enabled .Values.models.maas.enabled .Values.models.maas.callAsUser .Values.models.maas.userAccess.enabled -}}
true
{{- end -}}
{{- end -}}

{{/* Secret holding the API key for chat models (key: api-key) */}}
{{- define "multi-agents.maas.chatKeySecret" -}}
{{- if .Values.models.maas.enabled -}}maas-api-key{{- else -}}maas-external-credentials{{- end -}}
{{- end -}}

{{/* =========================================================================
NeMo Guardrails (TrustyAI) — Service <cr-name>:80
========================================================================= */}}
{{/* NeMo LLM rails endpoint: the cluster MaaS only when its certificate is trusted
     (NeMo's OpenAI client cannot skip TLS verification), else the external MaaS */}}
{{- define "multi-agents.guardrails.llmUrl" -}}
{{- if and .Values.models.maas.enabled .Values.models.maas.tlsVerify -}}
{{ include "multi-agents.maas.gatewayUrl" . }}
{{- else -}}
{{ include "multi-agents.maas.externalUrl" . }}
{{- end -}}
{{- end -}}

{{- define "multi-agents.guardrails.llmKeySecret" -}}
{{- if and .Values.models.maas.enabled .Values.models.maas.tlsVerify -}}maas-api-key{{- else -}}maas-external-credentials{{- end -}}
{{- end -}}

{{- define "multi-agents.guardrails.endpoint" -}}
http://{{ .Values.guardrails.name }}.{{ include "multi-agents.namespace" . }}.svc.cluster.local
{{- end -}}

{{/* ServingRuntime spec of GLiNER, shared by the runtime template of the dashboard and the
     ServingRuntime of the InferenceService */}}
{{- define "multi-agents.gliner.runtimeSpec" -}}
{{- $g := .Values.guardrails.gliner -}}
multiModel: false
supportedModelFormats:
  - name: gliner
    autoSelect: true
# odh-model-controller creates the metrics Service and ServiceMonitor of a deployment from these
# (OpenShift AI monitoring: Observe & monitor > Metrics > Models)
# (KServe's constants PrometheusPortAnnotationKey/PathAnnotationKey); /metrics/: the server's
# /metrics answers a redirect
annotations:
  prometheus.io/port: "8080"
  prometheus.io/path: /metrics/
containers:
  - name: kserve-container
    image: {{ include "multi-agents.image" (dict "root" . "image" $g.image) }}
    imagePullPolicy: {{ .Values.global.imagePullPolicy }}
    command: [python, server.py]
    # KServe puts the InferenceService name there: the model_name label of the metrics
    args: ["--served-model-name={{ "{{" }}.Name{{ "}}" }}"]
    env:
      - name: MODEL_NAME                 # the files put there by the storage-initializer
        value: /mnt/models
      - name: HF_HOME                    # the encoder's tokenizer, read from Hugging Face at start
        value: /tmp/hf
      - name: DEFAULT_LABELS
        value: {{ join "," $g.entities | quote }}
      {{- with $g.ignoredWords }}
      - name: IGNORED_WORDS              # unset = the server's built-in list
        value: {{ join "," . | quote }}
      {{- end }}
      - name: OMP_NUM_THREADS            # PyTorch threads = the CPU limit
        value: {{ $g.threads | quote }}
    ports:
      - containerPort: 8080
        protocol: TCP
    startupProbe:
      httpGet: {path: /health, port: 8080}
      periodSeconds: 10
      failureThreshold: 60
    readinessProbe:
      httpGet: {path: /health, port: 8080}
      periodSeconds: 10
    livenessProbe:
      httpGet: {path: /health, port: 8080}
      periodSeconds: 30
      timeoutSeconds: 5
{{- end -}}

{{/* GLiNER extraction endpoint called by NeMo: the KServe predictor Service or the plain
     Deployment's Service. KServe (OpenShift AI 3.6, Standard mode) makes the predictor Service
     headless: clients reach the pod itself, on the container port (8080), not the Service port 80 */}}
{{- define "multi-agents.guardrails.glinerEndpoint" -}}
{{- $ns := include "multi-agents.namespace" . -}}
{{- if eq .Values.guardrails.gliner.serving "kserve" -}}
http://{{ .Values.guardrails.gliner.kserve.name }}-predictor.{{ $ns }}.svc.cluster.local:8080/v1/extract
{{- else -}}
http://gliner-server.{{ $ns }}.svc.cluster.local:8080/v1/extract
{{- end -}}
{{- end -}}

{{/* NeMo config section that turns on its OpenTelemetry spans (OpenShift AI 3.6 docs) */}}
{{- define "multi-agents.guardrails.tracingConfig" -}}
{{- with .Values.guardrails.tracing }}
{{- if .enabled }}
tracing:
  enabled: true
  span_format: opentelemetry
  enable_content_capture: {{ .contentCapture }}
  adapters:
    - name: OpenTelemetry
{{- end }}
{{- end }}
{{- end -}}

{{/* OpenTelemetry environment of a NeMo server (OpenShift AI 3.6 docs): with
     OTEL_EXPORTER_OTLP_ENDPOINT set, the image's entrypoint starts the server under
     opentelemetry-instrument (SDK, OTLP exporter, HTTP spans); NeMo adds its rail spans.
     Usage: include "multi-agents.guardrails.otelEnv" (list $ "<service name>") */}}
{{- define "multi-agents.guardrails.otelEnv" -}}
{{- $root := index . 0 -}}
{{- with $root.Values.guardrails.tracing }}
{{- if .enabled }}
- name: OTEL_SERVICE_NAME
  value: {{ index $ 1 | quote }}
- name: OTEL_EXPORTER_OTLP_ENDPOINT
  value: {{ .endpoint | quote }}
- name: OTEL_EXPORTER_OTLP_PROTOCOL
  value: grpc
# the collector's certificate is signed by the service CA, in the bundle the operator builds
- name: OTEL_EXPORTER_OTLP_CERTIFICATE
  value: /etc/ssl/certs/ca-certificates.crt
- name: OTEL_METRICS_EXPORTER
  value: none
- name: OTEL_LOGS_EXPORTER
  value: none
{{- end }}
{{- end }}
{{- end -}}

{{/* =========================================================================
MLflow (RHOAI 3.5) — workspace = namespace, auth = pod ServiceAccount token
Usage: include "multi-agents.mlflow.env" (dict "root" $ "experiment" "<name>")
========================================================================= */}}
{{- define "multi-agents.mlflow.workspace" -}}
{{- .Values.mlflow.workspace | default (include "multi-agents.namespace" .) -}}
{{- end -}}

{{- define "multi-agents.mlflow.env" -}}
{{- $root := .root -}}
- name: MLFLOW_TRACKING_URI
  value: {{ $root.Values.mlflow.trackingUri | quote }}
- name: MLFLOW_EXPERIMENT_NAME
  value: {{ .experiment | quote }}
- name: MLFLOW_WORKSPACE
  value: {{ include "multi-agents.mlflow.workspace" $root | quote }}
- name: PROMPT_ALIAS
  value: {{ $root.Values.mlflow.prompts.alias | quote }}
- name: PROMPT_CACHE_TTL
  value: {{ $root.Values.mlflow.prompts.cacheTtlSeconds | quote }}
{{- end -}}

{{/* =========================================================================
MCP tools for the A2A agents: MCP Gateway (single federated endpoint) or
one Streamable HTTP endpoint per server
========================================================================= */}}
{{- define "multi-agents.mcp.agentEnv" -}}
{{- if .Values.mcpGateway.enabled -}}
- name: MCP_GATEWAY_URL
  value: {{ include "multi-agents.mcpGateway.agentUrl" . | quote }}
{{- else -}}
{{- $servers := list }}
{{- range $name := splitList " " (include "multi-agents.mcp.serverKeys" .) }}
{{- if (index $.Values.mcp $name).enabled }}{{ $servers = append $servers (printf "%s-server" $name) }}{{ end }}
{{- end }}
- name: MCP_SERVER_URL_TEMPLATE
  value: {{ printf "http://{server}.%s.svc.cluster.local:8080/mcp" (include "multi-agents.namespace" .) | quote }}
- name: MCP_SERVERS
  value: {{ join "," $servers | quote }}
{{- end -}}
{{- end -}}

{{/* =========================================================================
SPIFFE (ZTWIM): Workload API socket from the SPIFFE CSI driver
========================================================================= */}}
{{- define "multi-agents.spiffe.env" -}}
{{- if .Values.spiffe.enabled -}}
- name: SPIFFE_ENDPOINT_SOCKET
  value: unix:///spiffe-workload-api/spire-agent.sock
{{- end -}}
{{- end -}}

{{- define "multi-agents.spiffe.volumeMount" -}}
{{- if .Values.spiffe.enabled -}}
- name: spiffe-workload-api
  mountPath: /spiffe-workload-api
  readOnly: true
{{- end -}}
{{- end -}}

{{- define "multi-agents.spiffe.volume" -}}
{{- if .Values.spiffe.enabled -}}
- name: spiffe-workload-api
  csi:
    driver: {{ .Values.spiffe.csiDriver }}
    readOnly: true
{{- end -}}
{{- end -}}

{{/* OpenShift groups of the access profiles (JSON list) */}}
{{- define "multi-agents.auth.groups" -}}
{{- $groups := list -}}
{{- range $id, $p := .Values.auth.profiles }}{{ $groups = append $groups $p.group }}{{ end -}}
{{- $groups | toJson -}}
{{- end }}

{{/* "true" when the science database accounts are needed (the agent's sessions, the memory server) */}}
{{- define "multi-agents.science.database" -}}
{{- if and .Values.postgresql.enabled (or (and .Values.agents.enabled .Values.agents.science.enabled) .Values.mcp.memory.enabled) -}}true{{- end -}}
{{- end -}}

{{/* ServingRuntime spec of AIMNet2 (science agent), shared by the runtime template of the dashboard
     and the ServingRuntime of the InferenceService; the metrics as GLiNER's (Models dashboard) */}}
{{- define "multi-agents.aimnet.runtimeSpec" -}}
{{- $a := .Values.science.aimnet -}}
multiModel: false
supportedModelFormats:
  - name: aimnet2
    autoSelect: true
annotations:
  prometheus.io/port: "8080"
  prometheus.io/path: /metrics/
containers:
  - name: kserve-container
    image: {{ include "multi-agents.image" (dict "root" . "image" $a.image) }}
    imagePullPolicy: {{ .Values.global.imagePullPolicy }}
    command: [python, server.py]
    args: ["--served-model-name={{ "{{" }}.Name{{ "}}" }}"]
    env:
      - name: MODEL_PATH                 # the weights put there by the storage-initializer
        value: /mnt/models/{{ base $a.storageUri }}
      - name: MODEL_VERSION
        value: {{ $a.modelVersion | quote }}
      - name: NEB_MAX_STEPS
        value: {{ $a.nebMaxSteps | quote }}
      - name: OMP_NUM_THREADS            # PyTorch threads = the CPU limit
        value: {{ $a.threads | quote }}
    ports:
      - containerPort: 8080
        protocol: TCP
    startupProbe:
      httpGet: {path: /health, port: 8080}
      periodSeconds: 10
      failureThreshold: 60
    readinessProbe:
      httpGet: {path: /health, port: 8080}
      periodSeconds: 10
    livenessProbe:
      httpGet: {path: /health, port: 8080}
      periodSeconds: 30
      timeoutSeconds: 5
{{- end -}}

{{/* Container of the Model Registry Jobs (registered model, version, artifact; idempotent), through the
     registry's route. dict: root, registry (values: namespace, service, model, version, tlsVerify),
     uri, title, description, versionDescription, format */}}
{{- define "multi-agents.modelRegistry.container" -}}
{{- $r := .registry -}}
- name: register
  image: {{ .root.Values.global.cliImage }}
  resources:
    requests: {cpu: 20m, memory: 64Mi}
    limits: {cpu: 200m, memory: 256Mi}
  env:
  - {name: REGISTRY_URL, value: {{ printf "https://%s-rest.%s/api/model_registry/v1alpha3" $r.service (include "multi-agents.clusterDomain" .root) | quote }}}
  - {name: TLS_VERIFY, value: {{ $r.tlsVerify | quote }}}
  - {name: MODEL_NAME, value: {{ $r.model | quote }}}
  - {name: MODEL_VERSION, value: {{ $r.version | quote }}}
  - {name: MODEL_URI, value: {{ .uri | quote }}}
  - {name: MODEL_DESCRIPTION, value: {{ printf "%s: %s" .title .description | quote }}}
  - {name: VERSION_DESCRIPTION, value: {{ .versionDescription | quote }}}
  - {name: MODEL_FORMAT, value: {{ .format | quote }}}
  command: [python3, -c]
  args:
  - |
    import json, os, ssl, sys, urllib.error, urllib.parse, urllib.request
    base = os.environ["REGISTRY_URL"]
    token = open("/var/run/secrets/kubernetes.io/serviceaccount/token").read().strip()
    ctx = ssl.create_default_context()
    if os.environ["TLS_VERIFY"] != "true":
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE

    def call(method, path, body=None):
        req = urllib.request.Request(base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404 and method == "GET":
                return None
            sys.exit(f"{method} {path}: HTTP {e.code} {e.read()[:300]!r}")

    q = urllib.parse.quote
    name, version, uri = os.environ["MODEL_NAME"], os.environ["MODEL_VERSION"], os.environ["MODEL_URI"]
    model = call("GET", f"/registered_model?name={q(name)}") or call("POST", "/registered_models", {
        "name": name, "owner": "multi-agents",
        "description": os.environ["MODEL_DESCRIPTION"]})
    ver = call("GET", f"/model_version?name={q(version)}&parentResourceId={model['id']}") \
        or call("POST", f"/registered_models/{model['id']}/versions", {
            "name": version, "registeredModelId": model["id"], "author": "multi-agents",
            "description": os.environ["VERSION_DESCRIPTION"]})
    arts = (call("GET", f"/model_versions/{ver['id']}/artifacts") or {}).get("items", [])
    if not any(a.get("uri") == uri for a in arts):
        call("POST", f"/model_versions/{ver['id']}/artifacts", {
            "artifactType": "model-artifact", "name": name, "uri": uri,
            "modelFormatName": os.environ["MODEL_FORMAT"]})
    print(f"registered model {name} (id {model['id']}), version {version} (id {ver['id']}), artifact {uri}")
{{- end -}}


{{/* The chat models of the cluster MaaS (JSON list): models.maas.chatModels (provider external-maas,
     same name there) and the models of models.maas.extraProviders that have a host */}}
{{- define "multi-agents.maas.chatModels" -}}
{{- $models := .Values.models.maas.chatModels -}}
{{- range .Values.models.maas.extraProviders }}{{ if .host }}{{ range .models }}{{ $models = append $models .name }}{{ end }}{{ end }}{{ end -}}
{{- $models | toJson -}}
{{- end -}}

{{/* Model -> {provider, target}: the ExternalProvider of each chat model and its name there (JSON) */}}
{{- define "multi-agents.maas.modelTargets" -}}
{{- $t := dict -}}
{{- range .Values.models.maas.chatModels }}{{ $_ := set $t . (dict "provider" "external-maas" "target" .) }}{{ end -}}
{{- range $p := .Values.models.maas.extraProviders }}{{ if $p.host }}{{ range $p.models }}{{ $_ := set $t .name (dict "provider" $p.name "target" (.target | default .name)) }}{{ end }}{{ end }}{{ end -}}
{{- $t | toJson -}}
{{- end -}}


{{/* "true" when the MCP servers connect with their own PostgreSQL accounts */}}
{{- define "multi-agents.mcp.dbAccounts" -}}
{{- if and .Values.postgresql.enabled .Values.postgresql.serverAccounts.enabled -}}true{{- end -}}
{{- end -}}

{{/* The grants of the MCP servers' accounts (SQL, idempotent): everything revoked, then what each uses.
     Run by the mcp-db-accounts Job (existing database) and by init-postgres after init.sql. Dollar
     quoting with a tag: Kubernetes turns $$ into $ in a container's args. */}}
{{- define "multi-agents.mcp.dbGrants" -}}
{{- range $name, $acc := .Values.postgresql.serverAccounts.servers }}
DO $grant$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mcp_{{ $name }}') THEN
  REVOKE ALL ON ALL TABLES IN SCHEMA public FROM mcp_{{ $name }};
  GRANT SELECT ON {{ join ", " $acc.select }} TO mcp_{{ $name }};
  {{- with $acc.write }}
  GRANT INSERT, UPDATE ON {{ join ", " . }} TO mcp_{{ $name }};
  {{- end }}
END IF; END $grant$;
{{- end }}
{{- end -}}
