#!/bin/bash
# Integration of the realm with OpenShift (Keycloak image: bash + coreutils, no awk/python/curl):
#   groups of /config/groups.txt created if missing (the profiles the platform knows), the groups
#   mapper on the OpenShift client, and the demo users of /config/users.txt
#   ("username|group,group|firstName|lastName") seeded once: a missing user is created with these
#   groups, an existing one is never changed (membership is managed in Keycloak, like any IdP).
#   A password is set for each user without a key in the credentials Secret (mounted on
#   /existing); the passwords set here are written to /work/new (in memory) for the next
#   container, which stores them.
# Env: KC_URL REALM CLIENT_ID MAPPER_NAME EMAIL_DOMAIN KC_ADMIN_USER KC_ADMIN_PASSWORD
set -euo pipefail

K=/opt/keycloak/bin/kcadm.sh
CFG=/tmp/kcadm.config
STATE=/config
EXISTING=/existing
INITIAL=/initial
OUT=/work/new
mkdir -p "$OUT"

# kcadm reads stdin: never let it consume the input of a loop
kc() { "$K" "$@" --config "$CFG" </dev/null; }

# "true" when the newline-separated list $1 holds the line $2
has_line() { case $'\n'"$1"$'\n' in *$'\n'"$2"$'\n'*) return 0 ;; esac; return 1; }

group_id() {
  local id name
  while IFS=, read -r id name; do
    [ "$name" = "$1" ] && { echo "$id"; return 0; }
  done < <(kc get groups -r "$REALM" --fields id,name --format csv --noquotes -q max=1000)
  return 0
}

gen_password() {
  local a
  a=$(head -c 600 /dev/urandom | LC_ALL=C tr -dc 'A-Za-z0-9' | cut -c1-18)
  printf '%s-%s-%s' "${a:0:6}" "${a:6:6}" "${a:12:6}"
}

json_escape() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }

kc config credentials --server "$KC_URL" --realm master --user "$KC_ADMIN_USER" --password "$KC_ADMIN_PASSWORD" >/dev/null
echo "logged in to $KC_URL (realm $REALM)"

# ---------------------------------------------------------------- groups
MANAGED_GROUPS=$(grep -v '^[[:space:]]*$' "$STATE/groups.txt" || true)
while read -r g; do
  [ -z "$g" ] && continue
  if [ -n "$(group_id "$g")" ]; then
    echo "group $g: present"
  else
    kc create groups -r "$REALM" -s name="$g" >/dev/null
    echo "group $g: created"
  fi
done <<< "$MANAGED_GROUPS"

# ---------------------------------------------------------------- groups claim on the OpenShift client
CID=$(kc get clients -r "$REALM" -q clientId="$CLIENT_ID" --fields id --format csv --noquotes)
[ -n "$CID" ] || { echo "client $CLIENT_ID not found in realm $REALM"; exit 1; }
MAPPERS=$(kc get "clients/$CID/protocol-mappers/models" -r "$REALM" --fields name --format csv --noquotes)
if has_line "$MAPPERS" "$MAPPER_NAME"; then
  echo "mapper $MAPPER_NAME on $CLIENT_ID: present"
else
  kc create "clients/$CID/protocol-mappers/models" -r "$REALM" -s name="$MAPPER_NAME" -s protocol=openid-connect \
    -s protocolMapper=oidc-group-membership-mapper -s 'config."claim.name"=groups' -s 'config."full.path"=false' \
    -s 'config."id.token.claim"=true' -s 'config."access.token.claim"=true' -s 'config."userinfo.token.claim"=true' >/dev/null
  echo "mapper $MAPPER_NAME on $CLIENT_ID: created"
fi

# ---------------------------------------------------------------- demo users (seeded once)
while IFS='|' read -r u groups first last; do
  [ -z "$u" ] && continue
  id=$(kc get users -r "$REALM" -q username="$u" -q exact=true --fields id --format csv --noquotes)
  if [ -z "$id" ]; then
    id=$(kc create users -r "$REALM" -s username="$u" -s enabled=true -s emailVerified=true \
      -s "email=$u@$EMAIL_DOMAIN" -s "firstName=${first:-$u}" -s "lastName=${last:-Demo}" -s 'requiredActions=[]' -i)
    IFS=, read -ra wanted <<< "$groups"
    for g in "${wanted[@]}"; do
      [ -z "$g" ] && continue
      has_line "$MANAGED_GROUPS" "$g" || { echo "user $u: group $g is not in the managed groups"; exit 1; }
      gid=$(group_id "$g")
      kc update "users/$id/groups/$gid" -r "$REALM" -s realm="$REALM" -s userId="$id" -s groupId="$gid" -n
    done
    echo "user $u: created in $groups"
  else
    echo "user $u: present, managed in Keycloak"
  fi

  # password: only when the credentials Secret has no key for the user
  if [ -s "$EXISTING/$u" ]; then
    echo "user $u: password kept"
  else
    if [ -s "$INITIAL/$u" ]; then pw=$(cat "$INITIAL/$u"); src=initial; else pw=$(gen_password); src=generated; fi
    printf '{"type":"password","temporary":false,"value":"%s"}' "$(json_escape "$pw")" > /tmp/credential.json
    kc update "users/$id/reset-password" -r "$REALM" -f /tmp/credential.json -n
    rm -f /tmp/credential.json
    printf '%s' "$pw" > "$OUT/$u"
    unset pw
    echo "user $u: password set ($src)"
  fi
done < "$STATE/users.txt"

echo "realm $REALM in sync"
