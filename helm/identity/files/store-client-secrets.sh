#!/bin/bash
# Stores the OIDC client credentials read by keycloak-sync.sh (/work/clients/<Secret>/<key>) in one
# Secret per client, keys replaced at every sync (a secret regenerated in Keycloak follows). Their
# consumers copy them with a Role limited to that Secret. Env: NAMESPACE
set -euo pipefail
shopt -s nullglob

for dir in /work/clients/*/; do
  secret=$(basename "$dir")
  if ! oc get secret "$secret" -n "$NAMESPACE" >/dev/null 2>&1; then
    oc create secret generic "$secret" -n "$NAMESPACE" >/dev/null
    oc label secret "$secret" -n "$NAMESPACE" app.kubernetes.io/part-of=identity >/dev/null
  fi
  args=()
  for f in "$dir"*; do args+=("--from-file=$(basename "$f")=$f"); done
  oc set data "secret/$secret" -n "$NAMESPACE" "${args[@]}" >/dev/null
  echo "stored in $secret: client $(cat "$dir/client-id")"
done
