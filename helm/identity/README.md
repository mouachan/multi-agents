# identity

Keycloak (Red Hat build of Keycloak) as the single source of roles:

1. **Job `<release>-keycloak-sync`** (namespace `keycloak`, Helm post-install/post-upgrade hook =
   Argo CD PostSync, re-run at every sync). Idempotent; it sets up the integration, not the people:
   - the `groups` of `values.yaml` (the profiles the platform knows), created if missing;
   - the `groups` protocol mapper (group membership, short names) on the OpenShift client;
   - the demo `users`, seeded once: a missing user is created (enabled, verified e-mail
     `<username>@<emailDomain>`) with its `groups`; an existing user is never changed. Who is in
     which group is managed in Keycloak (admin console, federation), as with any customer IdP;
     other groups and users of the realm (e.g. `admin`, `admins`, `users`) are never touched;
   - a password for each user without a key in Secret `keycloak-demo-users`: the key of the
     optional Secret `identity-initial-passwords` (created by hand before the first sync), or a
     generated one. The passwords are stored in `keycloak-demo-users` (one key per user) and never
     changed again; delete a key to reset that password at the next sync.
2. **OAuth `cluster`**: the Keycloak OpenID provider with the `groups` claim. OpenShift creates the
   user's groups at login and keeps the membership in sync with Keycloak, so RBAC, MaaS
   subscriptions and agent profiles (chart `multi-agents`) follow Keycloak.
3. **ClusterRoleBindings** to groups: `cluster-admins` → `cluster-admin`.

## Required values (cluster-specific, never committed)

| Value | Example |
|---|---|
| `keycloak.url` | `https://sso.<apps-domain>` |
| `oauth.provider.issuer` | `https://sso.<apps-domain>/realms/sso` |
| `oauth.provider.clientSecretName` | `oc get oauth cluster -o jsonpath='{.spec.identityProviders[0].openID.clientSecret.name}'` |

The render fails while one of them is a placeholder: a wrong issuer would lock everyone out.
Check `keycloak.image` against the running Keycloak (`oc get pod keycloak-0 -n keycloak -o
jsonpath='{.spec.containers[0].image}'`).

```bash
# optional, before the first sync: chosen passwords instead of generated ones
oc create secret generic identity-initial-passwords -n keycloak --from-literal=<user>=<password>
# the passwords
oc extract secret/keycloak-demo-users -n keycloak --to=-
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
