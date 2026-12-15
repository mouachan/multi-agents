# Troubleshooting

## OGX Cannot Reach the Models

**Check**:
```bash
oc get ogxserver -n <NAMESPACE>
oc get pods -n <NAMESPACE> | grep ogx
oc logs <ogx-pod> -n <NAMESPACE> | grep -iE "error|401|403|model"

# MaaS objects and API key
oc get externalmodel,maasmodelref -n <NAMESPACE>
oc get maassubscription,maasauthpolicy -n models-as-a-service
oc get secret maas-api-key -n <NAMESPACE>
oc logs job/maas-api-key -n <NAMESPACE>                       # last install / upgrade (kept until the next one)
oc get jobs -n <NAMESPACE> | grep maas-api-key-check        # daily check (CronJob), then oc logs job/<name>
```

Common causes:
- **401/403 from the MaaS gateway**: the `maas-api-key` Secret is missing or expired (`models.maas.keyExpiration`), or the `MaaSSubscription` does not list the model. The Job `maas-api-key` (every install/upgrade) and the CronJob `maas-api-key-check` (daily, `models.maas.keyCheckSchedule`) test the key and mint a new one when the gateway refuses it, then restart OGX (and NeMo when it uses this key). To renew at once: `oc create job --from=cronjob/maas-api-key-check maas-api-key-now -n <NAMESPACE>`. "check inconclusive" in their logs means the gateway did not answer: see *The gateways hang after a cluster restart*.
- **Embedding errors**: embeddings are served by the external MaaS (`maas-direct` provider) — check `models.external.host` and `secrets.maasExternalApiKey`. The model id must match exactly (`nomic-embed-text-v1-5` with hyphens, not dots).
- **TLS errors**: with a self-signed MaaS gateway keep `models.maas.tlsVerify: false`.
- **Every model call fails after about 60 s** (OGX logs `RemoteProtocolError: ... incomplete chunked read`,
  the agents `OGX response failed: An unexpected error occurred`): the external MaaS refuses the key of the
  external models (`Authentication Error, Key is blocked`). `/v1/models` still answers 200, so test a real
  completion from the OGX pod:
  ```bash
  oc exec -n <NAMESPACE> deploy/ogx -- sh -c 'curl -sk -H "Authorization: Bearer $MAAS_API_KEY" \
    -H "Content-Type: application/json" https://maas.<apps-domain>/v1/chat/completions \
    -d "{\"model\": \"llama-scout-17b\", \"messages\": [{\"role\": \"user\", \"content\": \"Say OK\"}]}"'
  ```
  Fix: a valid key in `secrets.maasExternalApiKey` (`helm upgrade ... --reset-then-reuse-values
  --set-string secrets.maasExternalApiKey=<key> --timeout 30m`); the MaaS gateway takes it at once,
  and the upgrade restarts OGX and the guardrails, which read it as an environment variable (env
  `CHART_SECRETS_CHECKSUM` of their CRs).

## The gateways hang after a cluster restart

Every MCP tool call, or every model call, hangs then fails with 503; the gateway pod is
`Running`. The gateway started before Kuadrant served its wasm plugin and never loaded it. The
CronJob `gateway-watchdog` (every 5 min) probes the MCP gateway through its Service and restarts
it when the anonymous call does not get its 401 (any answer below 500 without an AuthPolicy);
with `gatewayWatchdog.maasGateway=true` it does the same for the RHOAI MaaS gateway in
`openshift-ingress`. A gateway started less than `gatewayWatchdog.startupGraceSeconds` ago is
left alone.

```bash
oc get jobs -n <NAMESPACE> | grep gateway-watchdog       # then oc logs job/<name>
oc rollout restart deploy/mcp-gateway-openshift-default -n <NAMESPACE>                         # by hand
oc rollout restart deploy/maas-default-gateway-data-science-gateway-class -n openshift-ingress
```

## The MaaS answers one time in two after a cluster restart

On AWS, a node of the load balancer in front of the MaaS gateway can stop forwarding after a
cluster restart: the calls to `maas.<apps-domain>` time out on one of its IP addresses (OGX, the
developers' workstations). Test each address, then recreate the Service: the Gateway recreates it at
once with a new load balancer, and its DNSRecord (owned by the Service) publishes the new one; the
MaaS is down for a few minutes.

```bash
H=maas.<apps-domain>
for ip in $(dig +short $H); do echo "$ip $(curl -s -m 8 -o /dev/null -w '%{http_code}' --resolve $H:443:$ip https://$H/v1/models)"; done   # 401 expected
oc delete svc maas-default-gateway-data-science-gateway-class -n openshift-ingress
oc get dnsrecord -n openshift-ingress     # the new target, then test each new address again
```

## The agents call no tool (RHOAI 3.5.6 and later)

Every processing ends in manual review with a confidence of 0, the chat answers are empty, the agents
log `Guided step <tool> failed: no <tool> call in the model's answer` and OGX
`requests to private IP addresses are not allowed (mcp-gateway-openshift-default...)`. OGX of RHOAI
3.5.6+ refuses an MCP `server_url` that resolves to a private address (fix of CVE-2026-85666, no
allowlist), and an automatic operator upgrade can bring it at a cluster restart. The agents must use
the external route of the MCP Gateway (`mcpGateway.external.enabled=true`, on in
`values-rhoai36.yaml`, requires `auth.enabled`):

```bash
oc get installplan -n redhat-ods-operator                    # the RHOAI version just installed
oc set env deploy/claims-agent -n <NAMESPACE> --list | grep MCP_GATEWAY_URL   # https://mcp-gateway-<namespace>.<apps-domain>/mcp expected
```

## A2A Agent Calls Fail

```bash
oc get pods -l component=a2a-agent -n <NAMESPACE>
oc logs deploy/claims-agent -n <NAMESPACE>
oc exec -n <NAMESPACE> deploy/backend -- curl -s http://claims-agent:8090/health
```

Common issues:
- **401 / 403 with SPIFFE enabled**: the backend has no SPIFFE CSI socket (ZTWIM not installed, or installed in `openshift-operators`), or the caller is not `/ns/<ns>/sa/backend`.
- **Agents not ready after a cluster restart** (`SPIFFE socket file "/spiffe-workload-api/spire-agent.sock" does
  not exist`, startup probe failures): the SPIRE agents start with a trust bundle the restarted SPIRE server
  no longer signs (`x509: certificate signed by unknown authority`, `Trust Bundle and Server dont agree`).
  They bootstrap again by themselves about ten minutes later, then the A2A agents become ready:
  `oc get pods -n zero-trust-workload-identity-manager`.
- **Unknown profile**: the backend's agent profile id must match a profile of the agent (`agents/<domain>-agent/agent.py`).
- **Empty prompt**: MLflow unreachable and no ConfigMap fallback — check `oc logs job/prompt-sync`.

## RAG Returns No Similar Claims

**Check**:
```bash
# Verify embeddings exist
oc exec postgresql-0 -n <NAMESPACE> -- \
  psql -U multi_agent_user -d multi_agent_db -c \
  "SELECT COUNT(*) FROM claim_documents WHERE embedding IS NOT NULL;"
```

**Solution**: ensure `data-init` completed (`oc logs job/<release>-data-init`): it embeds the documents of
the precedents and the reference data, and retries the missing ones on every `helm upgrade`. The
backend embeds the document of each case it processes.

## OCR Fails or Times Out

The OCR server sends PDF page images to the vision model (`models.vision`) through OGX `/v1/chat/completions`. If it fails:
- Check the OCR server and OGX logs for inference errors
- Verify the vision model is listed in `models.maas.chatModels`
- Each page takes ~5-10 seconds, multi-page documents take longer
- Page images are sent as grayscale JPEG shrunk to at most `OCR_MAX_IMAGE_B64_KB` (default 60 KB of base64): the MaaS gateway stalls on request bodies above ~90 KB

## NeMo Guardrails Not Working

```bash
# Check NemoGuardrails CR status
oc get nemoguardrails -n <NAMESPACE>

# Check guardrails pod logs
oc get pods -n <NAMESPACE> | grep guardrails
oc logs <guardrails-pod> -n <NAMESPACE>

# Verify the config is mounted
oc describe nemoguardrails multi-agents-guardrails -n <NAMESPACE>
```

Common issues:
- **Wrong endpoint or port**: the service listens on port **80** (`http://<guardrails.name>.<ns>.svc.cluster.local`) and the agents call `POST /v1/checks`.
- **Model 401**: the `model` field must be the LLM name (`models.guardrails`, e.g. `llama-scout-17b`), not the config id.
- **Unknown config**: `guardrails.config_id` must equal `guardrails.configId` (`multi-agents`).
- **Pod not starting**: the `trustyai` component must be `Managed` in the DataScienceCluster.

## MLflow Traces Not Appearing

```bash
# Check backend / agent logs for trace export
oc logs deployment/backend -n <NAMESPACE> | grep -iE "mlflow|otlp|trace"
oc logs deployment/claims-agent -n <NAMESPACE> | grep -iE "mlflow|otlp|trace|prompt"

# Verify RBAC
oc get rolebinding mlflow-integration -n <NAMESPACE>

# MLflow URL (must keep the /mlflow prefix)
oc get mlflow mlflow -o jsonpath='{.status.address.url}{"\n"}'
```

Common issues:
- **403 Forbidden**: Missing `mlflow-integration` RoleBinding — set `mlflow.enabled=true` in Helm values
- **404 on `/v1/traces` or prompts**: the tracking URI lost its `/mlflow` prefix
- **RESOURCE_DOES_NOT_EXIST**: the experiment does not exist yet — the backend creates it at startup; check the MLflow connectivity
- **MLflow not up when the backend or an agent starts** (e.g. after a cluster restart): they keep
  running untraced and retry the tracing setup in the background (10, 20, 30, 60, 120 s, then every
  5 min), so traces come back by themselves within minutes. A `oc rollout restart` is only needed if
  the logs keep saying `MLflow experiment not resolved yet` once MLflow answers.

## Data Init Fails

```bash
# OpenShift
oc get jobs -n <NAMESPACE>
oc logs job/<release>-data-init -n <NAMESPACE>

# Local
podman logs multi-agents-data-init
```

Common causes: OGX not healthy yet, the OCR server not started, the vision model unreachable (the
precedents are read again on the next run). `helm install/upgrade` failing with `timed out waiting
for the condition` on a hook: data-init and the catalog restart outlast Helm's 5 min default, use
`--timeout 30m`. Each `init-postgres` attempt waits 5 min for PostgreSQL, then fails and logs why (pod not
ready, or a password changed in `postgresql-secret` after the first start).

## A tool answers `success: false`

The MCP servers return `{"success": false, "error": "..."}` for an expected refusal (unknown case
number, no OCR text yet) and for a failure (logged with its traceback in the server's pod):

```bash
oc logs deploy/claims-server -n <NAMESPACE> | grep -B2 -A20 "Tool .* failed"
```

## Personal data appears in an agent answer

* In the user's own message: the input rails mask it; check `guardrails` in the chat trace panel
  (`modified`), and NeMo's logs.
* In tool results: the MCP servers mask the personal fields always, and the free text through NeMo
  (`GUARDRAILS_ENDPOINT` of the MCP server pods); a warning `NeMo masking failed` in their logs means
  the patterns were used instead (names are then not masked).
* Person names in French free text are not detected by Presidio's English model (known limitation).
  GLiNER masks them (`guardrails.gliner`, threshold 0.65; role words such as *client* or *assuré*
  are never masked, `guardrails.gliner.ignoredWords`).
* Phone numbers in answers: the output rails mask French numbers (`FR_PHONE`) and international
  ones written with `+` or `00` and a country code (`INTL_PHONE`); other digit runs are left as they
  are on purpose (case numbers, amounts).

## A tool is not allowed, or a tool call is refused (MCP Gateway)

The backend gives the agents only the tools the user may call, so the gateway should not refuse
any. When the chat says the profile does not allow a tool, or a processing answers `403` with
missing tools: check the user's groups (`oc get groups`), `auth.agentTools`, and the roles
`agent-<domain>` (`oc get role agent-claims -o yaml`). Rights are cached one minute by the backend.
A refusal by the gateway itself (`mcp-tools-rbac`, 403 when the router opens the session to the
server) reaches the client as a `500` of the broker: the backend's list and the gateway's RBAC
differ (e.g. a role changed less than a minute ago).

## "The token quota of your profile is used up"

The MaaS answered 429 for this user: the tokens of the last window exceed the quota of the user's
profile (`auth.profiles.<id>.tokenQuota`, `oc get maassubscription -n models-as-a-service`). Wait for
the window to pass, or raise the profile's limit. The counters are per person: the other members of
the profile are not affected. The subscriptions a user may use: `curl -sk
https://maas.<cluster-domain>/maas-api/v1/subscriptions -H "Authorization: Bearer $(oc whoami -t)"`;
the backend logs `MaaS key minted for <user> on subscription <name>` (the profile of highest
priority). `No MaaS key for <user>` means the MaaS refused to mint it: the platform key is used
(no quota per profile) until the cause is fixed.
