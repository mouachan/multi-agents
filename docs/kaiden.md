# Developers: Kaiden on Red Hat AI

A developer works with a coding agent on their workstation, in [Kaiden](https://openkaiden.ai/), and
the platform decides which models, which tools, for whom and how much:

```mermaid
graph LR
    D["Kaiden<br/>OpenCode in an OpenShell sandbox"] -->|"MaaS key (quota of the profile)"| M["Models-as-a-Service"]
    D -->|"OpenShift token"| G["MCP Gateway<br/>(external listener)"]
    K["Kaiden"] -->|"GET /v0/servers"| R["MCP registry<br/>(one entry: the gateway)"]
    G -->|"tool allowed for the profile"| S["MCP servers<br/>claims · tenders · postal · tracking · rag · ocr"]
```

| Need | Red Hat AI | In Kaiden |
|---|---|---|
| Models | MaaS: the models granted to the user's group, a personal API key, the token quota of the subscription, usage per person | Provider "OpenAI compatible": MaaS URL and key |
| Tools | MCP Gateway: one endpoint, the user's OpenShift token on every request, each tools/call checked against the profile (RBAC), personal data masked by the servers | MCP server "Multi-agents (Red Hat AI)" from the platform's registry |
| Isolation | The same OpenShell as the sandbox of the platform's agents | Sandbox: network denied except the hosts allowed |

## Platform side

Two values of the chart, off by default (`values-rhoai36.yaml` turns on the first):

```bash
helm upgrade multi-agents helm/multi-agents -n multi-agents --reset-then-reuse-values \
  --set mcpGateway.external.enabled=true \
  --set mcpGateway.external.registry.enabled=true
```

* `mcpGateway.external`: a listener `mcp-external` on the MCP Gateway, its route to the broker and an
  OpenShift Route: `https://mcp-gateway-<namespace>.<apps-domain>/mcp`. The A2A agents use it too:
  OGX of RHOAI 3.5.6+ refuses an MCP `server_url` that resolves to a private address
  (CVE-2026-85666), so the in-cluster URL of the `mcp` listener fails there. AuthPolicy
  `mcp-gateway-users-external` requires an OpenShift user token; the tools/call go through the
  `mcps` listener and its per-profile check like in the cluster. Requires `auth.enabled`.
* `mcpGateway.external.registry`: `https://mcp-registry-<namespace>.<apps-domain>/v0/servers`, the
  format of the official MCP Registry (Kaiden lists MCP servers from registries only). One entry, the
  gateway, with the header `Authorization: Bearer {openshift_token}`. nginx (UBI) serving a ConfigMap;
  no secret in it.

The OpenShift AI MCP catalog describes MCP servers to deploy (image, secrets, variables): Kaiden
cannot read it (other API, other format, token required), and the developer must go through the
gateway, not to the servers.

Check:

```bash
GW=https://mcp-gateway-<namespace>.<apps-domain>/mcp
curl -s -o /dev/null -w '%{http_code}\n' -X POST $GW            # 401: a token is required
curl -s https://mcp-registry-<namespace>.<apps-domain>/v0/servers | jq '.servers[].server.title'
```

## Developer side

Tested with Kaiden 0.4.4 and its OpenCode sandbox image (OpenCode 2.0.22).

1. **MaaS key.** The models of the cluster users' subscription (`models.maas.userAccess`,
   `multi-agents-users`); a key of the user, bound to that subscription:

   ```bash
   curl -s -X POST https://maas.<apps-domain>/maas-api/v1/api-keys \
     -H "Authorization: Bearer $(oc whoami -t)" -H 'Content-Type: application/json' \
     -d '{"name": "kaiden", "expiresIn": "7d", "subscription": "multi-agents-users"}' | jq -r .key
   ```

2. **Model.** Kaiden › Settings › Resources › **OpenAI compatible** (not "OpenShift AI": that one
   lists the KServe InferenceServices of the cluster, not the MaaS): base URL
   `https://maas.<apps-domain>/v1`, the key. Use **gpt-oss-120b**: llama-scout-17b breaks the JSON
   of the tool calls in an agent loop.
3. **Tools.** Kaiden › MCP › Edit registries › add `https://mcp-registry-<namespace>.<apps-domain>`;
   install **Multi-agents (Red Hat AI)** with the token of `oc whoami -t` (it expires, usually after
   24 h: install it again with a new one).
4. **Skill.** Copy `kaiden/skills/multi-agents-dev` to
   `~/Library/Application Support/kaiden/skills/` (macOS): the agent learns the repository and its
   conventions.
5. **Sandbox.** Agent **OpenCode**, model gpt-oss-120b, MCP server multi-agents, skill
   multi-agents-dev, the folder of this repository. Network: allow `maas.<apps-domain>` and
   `mcp-gateway-<namespace>.<apps-domain>` only.

Example of a task:

> With the multi-agents MCP tools, look at a few claims (list_claims) to see which claim types exist.
> Then add an MCP tool get_claim_type_statistics to backend/mcp_servers/claims_server/server.py that
> returns the number of claims by type and status, in the style of the existing tools, with a test in
> backend/mcp_servers/tests/test_cases.py.

The OpenCode sandbox has no Python: the agent writes the code and the test, the tests run in
containers ([code guide](code-guide.md#tests)).

## Without Kaiden

The same agent, configured as Kaiden does, in podman (OpenCode's terminal UI):

```bash
mkdir -p ~/.config/opencode-ma && cat > ~/.config/opencode-ma/opencode.json <<'EOF'
{
  "model": "openai-compat/gpt-oss-120b",
  "provider": {"openai-compat": {"name": "openai", "npm": "@ai-sdk/openai-compatible",
    "options": {"apiKey": "{env:OPENAI_API_KEY}", "baseURL": "https://maas.<apps-domain>/v1"},
    "models": {"gpt-oss-120b": {"name": "gpt-oss-120b"}}}},
  "mcp": {"multi-agents": {"type": "remote", "enabled": true,
    "url": "https://mcp-gateway-<namespace>.<apps-domain>/mcp",
    "headers": {"Authorization": "Bearer {env:OCP_TOKEN}"}}}
}
EOF
podman run --rm -it -v .:/workspace:Z -v ~/.config/opencode-ma:/root/.config/opencode:Z -w /workspace \
  -e OPENAI_API_KEY=<maas-key> -e OCP_TOKEN="$(oc whoami -t)" \
  ghcr.io/openkaiden/openshell-image-opencode@sha256:9e059ed9992619aae7d45e3922864d140d1c3208086cea61eac693f17319342c
```

Run it in a terminal: `opencode run` without a terminal stops after the first tool call.

## Limits

* Kaiden is 0.x: its configuration and APIs change between versions.
* The developer's calls go to the MaaS and the gateway directly: no NeMo Guardrails on the prompts and
  no MLflow trace, unlike the platform's agents. The masking of personal data in the tool results
  applies.
* `tools/list` is not filtered by profile: the developer sees every tool, and can call those of the
  profile only. A refused call answers 500 ("server returned 4xx for initialize"), not 403.
* Claude Code in Kaiden takes Anthropic or Vertex AI models only.
* MaaS external models and the MCP Gateway are Technology Preview, OpenShell Developer Preview.

## Troubleshooting

| Symptom | Cause |
|---|---|
| No model in Kaiden | Wrong URL (it ends with `/v1`) or expired key: `curl https://maas.<apps-domain>/v1/models -H "Authorization: Bearer <key>"` |
| MCP server in error, 401 | Expired OpenShift token: install the server again with a new `oc whoami -t` |
| The agent cannot reach the models or the tools | Hosts not allowed in the sandbox's network policy |
| A tool call fails with 500 | The tool is not in the user's profile ([access profiles](configuration.md)) |
| Calls hang or fail one time in two | A node of the MaaS load balancer after a cluster restart: [troubleshooting](troubleshooting.md#the-maas-answers-one-time-in-two-after-a-cluster-restart) |
