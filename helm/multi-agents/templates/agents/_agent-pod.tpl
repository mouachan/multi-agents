{{- /*
Environment of a domain agent (a list of name/value), in its pod and in its OpenShell sandbox
(.openshell: loopback listener, the sandbox's service URL as public URL, no SPIFFE socket;
templates/openshell/reconciler.yaml turns the list into the sandbox's environment and adds what only
a sandbox needs). dict: root, name, agent, app, sandbox, openshell
*/}}
{{- define "multi-agents.agent.env" -}}
{{- $root := .root }}{{- $name := .name }}{{- $agent := .agent }}{{- $app := .app }}
{{- $ns := include "multi-agents.namespace" $root -}}
- name: AGENT_ID
  value: {{ $name | quote }}
- name: AGENT_PORT
  value: "8090"
{{- if .openshell }}
- {name: AGENT_HOST, value: 127.0.0.1}
{{- end }}
- name: AGENT_PUBLIC_URL
  value: {{ include "multi-agents.agent.url" (dict "root" $root "name" $name) | quote }}
- name: OGX_ENDPOINT
  value: {{ include "multi-agents.ogx.endpoint" $root | quote }}
- name: OGX_DEFAULT_MODEL
  value: {{ include "multi-agents.ogx.chatModel" ($agent.model | default $root.Values.models.reasoning) | quote }}
{{- with $root.Values.models.processing }}
- name: OGX_PROCESS_MODEL
  value: {{ include "multi-agents.ogx.chatModel" . | quote }}
{{- end }}
- name: OGX_MAX_TOKENS
  value: {{ $root.Values.agents.maxTokens | quote }}
- name: OGX_TIMEOUT
  value: {{ $root.Values.agents.timeout | quote }}
{{- if eq $name "science" }}
{{- include "multi-agents.science.agentEnv" . | nindent 0 }}
{{- else }}
{{- include "multi-agents.mcp.agentEnv" $root | nindent 0 }}
{{- end }}
{{- if $root.Values.guardrails.enabled }}
- name: GUARDRAILS_ENDPOINT
  value: {{ include "multi-agents.guardrails.endpoint" $root | quote }}
- name: GUARDRAILS_CONFIG_ID
  value: {{ $root.Values.guardrails.configId | quote }}
{{- if $root.Values.guardrails.injection.enabled }}
- name: GUARDRAILS_INPUT_PRECHECK_CONFIG_IDS
  value: {{ $root.Values.guardrails.injection.configId | quote }}
{{- end }}
- name: GUARDRAILS_FAIL_OPEN
  value: {{ $root.Values.guardrails.failOpen | quote }}
- name: GUARDRAILS_MODEL
  value: {{ $root.Values.models.guardrails | quote }}
{{- end }}
{{- if $root.Values.mlflow.enabled }}
{{- /* same experiment as the backend: the agent spans join the backend traces (traceparent) */}}
{{- include "multi-agents.mlflow.env" (dict "root" $root "experiment" $root.Values.mlflow.experimentName) | nindent 0 }}
{{- end }}
{{- if $root.Values.spiffe.enabled }}
{{- if not .openshell }}
{{- include "multi-agents.spiffe.env" $root | nindent 0 }}
{{- end }}
- name: SPIFFE_ALLOWED_IDS
  value: {{ printf "/ns/%s/sa/backend" $ns | quote }}
{{- end }}
- name: PROMPTS_DIR
  value: /opt/app-root/prompts
{{- if or .sandbox .openshell }}
- {name: HOME, value: /tmp}
- {name: PYTHONDONTWRITEBYTECODE, value: "1"}
{{- end }}
- name: LOG_LEVEL
  value: {{ $agent.logLevel | default "INFO" | quote }}
{{- end }}

{{- /*
What the science agent (LangChain, agents/science-agent) calls itself instead of OGX: the chat model
on the MaaS gateway (with the user's MaaS key), the MCP Gateway in the cluster (with the user's
token), and its session store in PostgreSQL (its own account, schema science_sessions). In an
OpenShell sandbox the password comes from the reconciler (envFiles). dict: as multi-agents.agent.env
*/}}
{{- define "multi-agents.science.agentEnv" -}}
{{- $root := .root }}{{- $agent := .agent }}
{{- $db := $root.Values.science.database -}}
- name: MODEL_BASE_URL
  value: {{ include "multi-agents.maas.chatUrl" $root | quote }}
{{- $model := $agent.model | default $root.Values.models.reasoning }}
- name: MODEL_NAME                       # the name the cluster MaaS expects in the requests
  value: {{ (get (include "multi-agents.maas.modelTargets" $root | fromJson) $model | default (dict "target" $model)).target | quote }}
- name: MODEL_TLS_VERIFY
  value: {{ ternary $root.Values.models.maas.tlsVerify true $root.Values.models.maas.enabled | quote }}
- name: MCP_GATEWAY_URL
  value: {{ include "multi-agents.mcpGateway.url" $root | quote }}
- name: AGENT_MAX_STEPS
  value: {{ $agent.maxSteps | default 12 | quote }}
- name: SESSIONS_DB_HOST
  value: {{ printf "postgresql.%s.svc.cluster.local" (include "multi-agents.namespace" $root) | quote }}
- name: SESSIONS_DB_PORT
  value: "5432"
- name: SESSIONS_DB_NAME
  value: {{ $root.Values.postgresql.auth.database | quote }}
- name: SESSIONS_DB_USER
  value: {{ $db.sessionsUser | quote }}
{{- if not .openshell }}
- name: SESSIONS_DB_PASSWORD
  valueFrom:
    secretKeyRef: {name: {{ $db.secret }}, key: sessions-password}
{{- end }}
{{- end }}

{{- /*
Pod template of a domain agent (metadata + spec), shared by its Deployment and its Agent Sandbox.
dict: root, name (claims|tenders|postal), agent (values), app (<name>-agent), sandbox (bool)
*/}}
{{- define "multi-agents.agent.pod" -}}
{{- $root := .root }}{{- $name := .name }}{{- $agent := .agent }}{{- $app := .app }}
{{- $ns := include "multi-agents.namespace" $root }}
metadata:
  labels:
    app: {{ $app }}
    component: a2a-agent
    agent-domain: {{ $name }}
  annotations:
    checksum/prompts: {{ $root.Files.Glob "files/prompts/agents/*" | toString | sha256sum | trunc 16 }}
spec:
  serviceAccountName: {{ $app }}
  {{- if .sandbox }}
  # OpenShell-style sandbox: non-root, no privilege escalation, read-only root filesystem
  securityContext:
    runAsNonRoot: true
    seccompProfile: {type: RuntimeDefault}
  {{- end }}
  containers:
  - name: agent
    image: {{ include "multi-agents.image" (dict "root" $root "image" $agent.image) }}
    imagePullPolicy: {{ $root.Values.global.imagePullPolicy }}
    ports:
    - containerPort: 8090
      name: http
      protocol: TCP
    env:
    {{- include "multi-agents.agent.env" . | nindent 4 }}
    {{- if .sandbox }}
    securityContext:
      allowPrivilegeEscalation: false
      readOnlyRootFilesystem: true
      capabilities: {drop: [ALL]}
    {{- end }}
    volumeMounts:
    - name: prompts
      mountPath: /opt/app-root/prompts
    {{- if .sandbox }}
    - {name: tmp, mountPath: /tmp}
    {{- end }}
    {{- include "multi-agents.spiffe.volumeMount" $root | nindent 4 }}
    resources:
      {{- toYaml $agent.resources | nindent 6 }}
    startupProbe:
      httpGet:
        path: /health
        port: 8090
      periodSeconds: 5
      failureThreshold: 24
    livenessProbe:
      httpGet:
        path: /health
        port: 8090
      periodSeconds: 20
      timeoutSeconds: 3
    readinessProbe:
      httpGet:
        path: /.well-known/agent-card.json
        port: 8090
      periodSeconds: 10
      timeoutSeconds: 3
  volumes:
  - name: prompts
    configMap:
      name: agent-prompts
  {{- if .sandbox }}
  - name: tmp
    emptyDir: {sizeLimit: 256Mi}
  {{- end }}
  {{- include "multi-agents.spiffe.volume" $root | nindent 2 }}
{{- end }}
