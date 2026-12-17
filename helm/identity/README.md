# identity

Keycloak (Red Hat build of Keycloak) as the single source of roles:

1. **Job `<release>-keycloak-sync`** (namespace `keycloak`, Helm post-install/post-upgrade hook =
   Argo CD PostSync, re-run at every sync). Idempotent; it sets up the integration, not the people:
   - the `roles` of `values.yaml`: client roles of the OpenShift client, created if missing; the
     `groups` protocol mapper sends a user's roles of this client (direct or through a team) in the
     `groups` claim, so OpenShift syncs each role as a group at login;
   - the `teams` (Keycloak groups), seeded once with their roles, then managed in Keycloak;
   - the demo `users`, seeded once in their teams (enabled, verified e-mail
     `<username>@<emailDomain>`), then managed in Keycloak; other groups and users of the realm
     (e.g. `admin`, `admins`, `users`) are never touched;
   - the `realmAdminTeams` get the role `realm-admin` (Keycloak console of the realm,
     `/admin/<realm>/console`), ensured at every sync;
   - the `legacyGroups` (previous model: one group = one profile), once: their declared members
     join their teams, then the groups are deleted;
   - a password for each user without a key in Secret `keycloak-demo-users`: the key of the
     optional Secret `identity-initial-passwords` (created by hand before the first sync), or a
     generated one. The passwords are stored in `keycloak-demo-users` (one key per user) and never
     changed again; delete a key to reset that password at the next sync;
   - with `openshell.enabled` (GitOps: `cluster.sandbox`), the Keycloak setup of the OpenShell
     gateway of the OpenShift AI 3.6 install guide, ensured at every sync: realm roles
     `openshell-admin` / `openshell-user` (read by the gateway in `realm_access.roles`) given to the
     `adminTeams` / `userTeams`; clients `openshell-api-openshell` (API audience, no flow),
     `openshell-dashboard-openshell` (confidential, PKCE S256, callback
     `https://<openshell.dashboardHost>/oauth2/callback`), `openshell-cli-openshell` (public, PKCE
     S256, `http://127.0.0.1/*`) and the `serviceClients` (client credentials, service account with
     `openshell-user`), the last three with the audience mapper `openshell-gateway-audience`. The
     confidential clients' credentials are stored in one Secret each (`openshell-dashboard-client`,
     `openshell-sandbox-server-client`: keys `client-id`, `client-secret`, and `subject` for a
     service client), which their consumers copy (`helm/openshell`, `helm/multi-agents`). With
     `openshell.automationClient.enabled` (GitOps: `cluster.sandboxAgents`), also the client
     `openshell-automation-openshell`: client credentials, service account with `openshell-admin`,
     Secret `openshell-automation-client`, used by the OpenShell reconciler of `helm/multi-agents`
     (workspace memberships, the agents' sandboxes).
2. **OAuth `cluster`**: the Keycloak OpenID provider with the `groups` claim. OpenShift creates the
   user's groups (= roles) at login and keeps the membership in sync with Keycloak, so RBAC, MaaS
   subscriptions and agent profiles (chart `multi-agents`), which name these groups, follow
   Keycloak: give a team a role, or put someone in a team, in the Keycloak admin console.
3. **ClusterRoleBindings** to groups: `cluster-admins` → `cluster-admin`.

## Required values (cluster-specific, never committed)

| Value | Example |
|---|---|
| `keycloak.url` | `https://sso.<apps-domain>` |
| `oauth.provider.issuer` | `https://sso.<apps-domain>/realms/sso` |
| `oauth.provider.clientSecretName` | `oc get oauth cluster -o jsonpath='{.spec.identityProviders[0].openID.clientSecret.name}'` |
| `openshell.dashboardHost` (with `openshell.enabled`) | `dashboard-openshell.<apps-domain>` |

The render fails while one of them is a placeholder: a wrong issuer would lock everyone out.
Check `keycloak.image` against the running Keycloak (`oc get pod keycloak-0 -n keycloak -o
jsonpath='{.spec.containers[0].image}'`).

```bash
# optional, before the first sync: chosen passwords instead of generated ones
oc create secret generic identity-initial-passwords -n keycloak --from-literal=<user>=<password>
# the passwords
oc extract secret/keycloak-demo-users -n keycloak --to=-
# OpenShell: the subject to add as member of the OpenShell workspace used by sandbox-server
# (done by the reconciler of helm/multi-agents when openshell.automationClient is enabled)
oc extract secret/openshell-sandbox-server-client -n keycloak --keys=subject --to=-
```

## OAuth ownership

The `OAuth` object exists before the chart (created by the cluster installer or its provisioning).
Argo CD applies it with server-side apply and must take the `spec.identityProviders` field over
from its current manager (force conflicts); it is never pruned nor deleted. With plain Helm, adopt
it first or install with `--set oauth.enabled=false`:

```bash
oc label oauth cluster app.kubernetes.io/managed-by=Helm
oc annotate oauth cluster meta.helm.sh/release-name=identity meta.helm.sh/release-namespace=keycloak
```
