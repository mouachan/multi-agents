#!/bin/bash
# Integration of the realm with OpenShift (Keycloak image: bash + coreutils, no awk/python/curl).
# Roles are what the platform knows; teams and people are managed in Keycloak:
#   - roles of /config/roles.txt: client roles of the OpenShift client, created if missing; the
#     mapper "$MAPPER_NAME" sends the user's roles of this client (direct or through a group) in
#     the "groups" claim: OpenShift syncs each one as a group at login;
#   - teams of /config/teams.txt ("team|role,role"): Keycloak groups seeded once (created with
#     these roles when missing, never changed afterwards);
#   - demo users of /config/users.txt ("username|team,team|firstName|lastName"): seeded once
#     (created in these teams when missing, never changed afterwards);
#   - teams of /config/realm-admins.txt get realm-admin of the realm (Keycloak console);
#   - legacy groups of /config/legacy.txt (one group = one profile, the previous model): their
#     declared members join their teams, then the group is deleted (once);
#   - a password for each user without a key in the credentials Secret (mounted on /existing),
#     written to /work/new (in memory) for the next container, which stores it.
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

join_team() {  # user id, username, team
  local gid
  gid=$(group_id "$3")
  [ -n "$gid" ] || { echo "team $3 not found"; exit 1; }
  kc update "users/$1/groups/$gid" -r "$REALM" -s realm="$REALM" -s userId="$1" -s groupId="$gid" -n
  echo "user $2: + team $3"
}

gen_password() {
  local a
  a=$(head -c 600 /dev/urandom | LC_ALL=C tr -dc 'A-Za-z0-9' | cut -c1-18)
  printf '%s-%s-%s' "${a:0:6}" "${a:6:6}" "${a:12:6}"
}

json_escape() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }

lines() { grep -v '^[[:space:]]*$' "$1" || true; }

kc config credentials --server "$KC_URL" --realm master --user "$KC_ADMIN_USER" --password "$KC_ADMIN_PASSWORD" >/dev/null
echo "logged in to $KC_URL (realm $REALM)"

CID=$(kc get clients -r "$REALM" -q clientId="$CLIENT_ID" --fields id --format csv --noquotes)
[ -n "$CID" ] || { echo "client $CLIENT_ID not found in realm $REALM"; exit 1; }

# ---------------------------------------------------------------- roles (client roles)
EXISTING_ROLES=$(kc get "clients/$CID/roles" -r "$REALM" --fields name --format csv --noquotes)
while read -r r; do
  [ -z "$r" ] && continue
  if has_line "$EXISTING_ROLES" "$r"; then echo "role $r: present"
  else kc create "clients/$CID/roles" -r "$REALM" -s name="$r" >/dev/null; echo "role $r: created"; fi
done <<< "$(lines "$STATE/roles.txt")"

# ---------------------------------------------------------------- the roles in the "groups" claim
mapper=""
while IFS=, read -r mid mname mtype; do
  [ "$mname" = "$MAPPER_NAME" ] && mapper="$mid,$mtype"
done < <(kc get "clients/$CID/protocol-mappers/models" -r "$REALM" --fields id,name,protocolMapper --format csv --noquotes)
if [ "${mapper#*,}" = oidc-usermodel-client-role-mapper ]; then
  echo "mapper $MAPPER_NAME on $CLIENT_ID: present"
else
  # another mapper with this name (the group membership one of the previous model): replaced
  [ -n "$mapper" ] && kc delete "clients/$CID/protocol-mappers/models/${mapper%%,*}" -r "$REALM"
  kc create "clients/$CID/protocol-mappers/models" -r "$REALM" -s name="$MAPPER_NAME" -s protocol=openid-connect \
    -s protocolMapper=oidc-usermodel-client-role-mapper -s "config.\"usermodel.clientRoleMapping.clientId\"=$CLIENT_ID" \
    -s 'config."claim.name"=groups' -s 'config."multivalued"=true' -s 'config."jsonType.label"=String' \
    -s 'config."id.token.claim"=true' -s 'config."access.token.claim"=true' -s 'config."userinfo.token.claim"=true' >/dev/null
  echo "mapper $MAPPER_NAME on $CLIENT_ID: client roles in the groups claim"
fi

# ---------------------------------------------------------------- teams (seeded once)
while IFS='|' read -r team roles; do
  [ -z "$team" ] && continue
  if [ -n "$(group_id "$team")" ]; then echo "team $team: present, managed in Keycloak"; continue; fi
  kc create groups -r "$REALM" -s name="$team" >/dev/null
  IFS=, read -ra wanted <<< "$roles"
  for r in "${wanted[@]}"; do
    [ -n "$r" ] && kc add-roles -r "$REALM" --gname "$team" --cclientid "$CLIENT_ID" --rolename "$r"
  done
  echo "team $team: created with roles $roles"
done <<< "$(lines "$STATE/teams.txt")"

# ---------------------------------------------------------------- Keycloak administrators
# Teams administering the realm in the Keycloak console (/admin/<realm>/console): role realm-admin
# of the realm-management client, added at every sync (never removed here)
while read -r t; do
  [ -z "$t" ] && continue
  [ -n "$(group_id "$t")" ] || { echo "realm admin team $t not found"; exit 1; }
  kc add-roles -r "$REALM" --gname "$t" --cclientid realm-management --rolename realm-admin
  echo "team $t: administers realm $REALM"
done <<< "$(lines "$STATE/realm-admins.txt")"

# ---------------------------------------------------------------- demo users (seeded once)
declare -A USER_TEAMS
while IFS='|' read -r u teams first last; do
  [ -z "$u" ] && continue
  USER_TEAMS[$u]=$teams
  id=$(kc get users -r "$REALM" -q username="$u" -q exact=true --fields id --format csv --noquotes)
  if [ -z "$id" ]; then
    id=$(kc create users -r "$REALM" -s username="$u" -s enabled=true -s emailVerified=true \
      -s "email=$u@$EMAIL_DOMAIN" -s "firstName=${first:-$u}" -s "lastName=${last:-Demo}" -s 'requiredActions=[]' -i)
    IFS=, read -ra wanted <<< "$teams"
    for t in "${wanted[@]}"; do [ -n "$t" ] && join_team "$id" "$u" "$t"; done
    echo "user $u: created"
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

# ---------------------------------------------------------------- legacy groups (once)
while read -r g; do
  [ -z "$g" ] && continue
  gid=$(group_id "$g")
  [ -z "$gid" ] && continue
  while IFS=, read -r mid mname; do
    [ -z "$mid" ] && continue
    if [ -z "${USER_TEAMS[$mname]:-}" ]; then echo "legacy group $g: $mname has no declared team, left without it"; continue; fi
    current=$(kc get "users/$mid/groups" -r "$REALM" --fields name --format csv --noquotes)
    IFS=, read -ra wanted <<< "${USER_TEAMS[$mname]}"
    for t in "${wanted[@]}"; do
      if [ -n "$t" ] && ! has_line "$current" "$t"; then join_team "$mid" "$mname" "$t"; current+=$'\n'"$t"; fi
    done
  done < <(kc get "groups/$gid/members" -r "$REALM" --fields id,username --format csv --noquotes -q max=1000)
  kc delete "groups/$gid" -r "$REALM"
  echo "legacy group $g: members moved to their teams, group deleted"
done <<< "$(lines "$STATE/legacy.txt")"

echo "realm $REALM in sync"
