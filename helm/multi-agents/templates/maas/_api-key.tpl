{{/*
Pod spec of the maas-api-key Job and of the maas-api-key-check CronJob (templates/maas/api-key-job.yaml):
keeps a valid cluster MaaS API key in Secret maas-api-key.
  - a key in the Secret is tested with an authenticated call (GET <gateway>/v1/models): kept on 2xx,
    replaced on 401/403 (expired after models.maas.keyExpiration, revoked), kept with a warning on
    anything else (gateway unreachable: no reason to drop a key that may be valid);
  - a new key is minted with the ServiceAccount token, bound to the namespace subscription;
  - a replaced key restarts the deployments that read it as an environment variable (OGX, NeMo when
    it calls the cluster MaaS): a hook cannot change the checksum env of their CRs. On the first mint
    they are still waiting for the Secret and start with it.
Usage: include "multi-agents.maas.keyPodSpec" (dict "root" $ "restart" (list "ogx"))
*/}}
{{- define "multi-agents.maas.keyPodSpec" -}}
{{- $root := .root -}}
{{- $ns := include "multi-agents.namespace" $root -}}
{{- $gateway := include "multi-agents.maas.gatewayUrl" $root -}}
restartPolicy: OnFailure
serviceAccountName: maas-key-minter
containers:
- name: mint
  image: {{ $root.Values.global.cliImage }}
  env:
  - name: MAAS_API
    value: {{ printf "%s/maas-api/v1/api-keys" (trimSuffix "/v1" $gateway) | quote }}
  - name: MAAS_MODELS
    value: {{ printf "%s/models" $gateway | quote }}
  - name: SUBSCRIPTION
    value: {{ $root.Values.models.maas.subscriptionName | quote }}
  - name: EXPIRES_IN
    value: {{ $root.Values.models.maas.keyExpiration | quote }}
  - name: RESTART
    value: {{ join " " .restart | quote }}
  resources:
    requests: {cpu: 50m, memory: 64Mi}
    limits: {cpu: 500m, memory: 512Mi}
  command:
  - /bin/bash
  - -c
  - |
    set -euo pipefail
    KEY=$(oc get secret maas-api-key -o jsonpath='{.data.api-key}' 2>/dev/null | base64 -d 2>/dev/null || true)
    if [ -n "${KEY}" ]; then
      # 200 only proves the cluster MaaS accepts the key, not that the external provider accepts
      # its own (docs/troubleshooting.md, "OGX Cannot Reach the Models")
      CODE=$(curl -sk -o /dev/null -m 30 -w '%{http_code}' -H "Authorization: Bearer ${KEY}" "${MAAS_MODELS}" || true)
      case "${CODE}" in
        2??) echo "Secret maas-api-key: key accepted by the MaaS gateway (HTTP ${CODE}), nothing to do"; exit 0 ;;
        401|403) echo "Secret maas-api-key: key refused by the MaaS gateway (HTTP ${CODE}), minting a new one" ;;
        *) echo "WARNING: MaaS gateway check inconclusive (HTTP ${CODE}): the current key is kept"; exit 0 ;;
      esac
    fi
    TOKEN=$(cat /var/run/secrets/kubernetes.io/serviceaccount/token)
    echo "Requesting a MaaS API key for subscription ${SUBSCRIPTION} ..."
    # Status checked explicitly: the ose-cli curl predates --fail-with-body
    RESP=$(curl -sk -w '\n%{http_code}' -X POST "${MAAS_API}" \
      -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" \
      -d "{\"name\":\"{{ $ns }}-ogx\",\"expiresIn\":\"${EXPIRES_IN}\",\"subscription\":\"${SUBSCRIPTION}\"}")
    CODE=$(echo "${RESP}" | tail -n1)
    BODY=$(echo "${RESP}" | sed '$d')
    case "${CODE}" in 2??) ;; *) echo "maas-api returned HTTP ${CODE}: ${BODY}"; exit 1 ;; esac
    NEW=$(echo "${BODY}" | tr -d '\n' | sed -n 's/.*"key"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
    [ -n "${NEW}" ] || { echo "No key in maas-api response"; exit 1; }
    oc create secret generic maas-api-key --from-literal=api-key="${NEW}" --dry-run=client -o yaml \
      | oc label --local -f - ogx.io/watch=true -o yaml | oc apply -f -
    echo "Secret maas-api-key updated"
    if [ -n "${KEY}" ]; then
      for d in ${RESTART}; do
        if oc get deployment "${d}" >/dev/null 2>&1; then
          oc rollout restart deployment "${d}"
        fi
      done
    fi
{{- end -}}
