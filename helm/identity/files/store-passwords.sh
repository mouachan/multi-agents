#!/bin/bash
# Stores the passwords set by keycloak-sync.sh (/work/new, one file per user) in the credentials
# Secret, without touching its other keys. Env: NAMESPACE SECRET
set -euo pipefail
shopt -s nullglob

files=(/work/new/*)
if [ ${#files[@]} -eq 0 ]; then
  echo "no new password"
  exit 0
fi

if ! oc get secret "$SECRET" -n "$NAMESPACE" >/dev/null 2>&1; then
  oc create secret generic "$SECRET" -n "$NAMESPACE" >/dev/null
  oc label secret "$SECRET" -n "$NAMESPACE" app.kubernetes.io/part-of=identity >/dev/null
fi

args=()
users=()
for f in "${files[@]}"; do
  args+=("--from-file=$(basename "$f")=$f")
  users+=("$(basename "$f")")
done
oc set data "secret/$SECRET" -n "$NAMESPACE" "${args[@]}" >/dev/null
echo "stored in $SECRET: ${users[*]}"
