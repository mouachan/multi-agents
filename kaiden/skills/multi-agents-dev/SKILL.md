---
name: multi-agents-dev
description: Change the multi-agents platform (Red Hat AI) - its MCP tools, agents and domains - with the data of the platform's MCP tools
---

# Developing on the multi-agents platform

AI agents process business cases (insurance claims CLM-..., construction tenders AO-..., postal
complaints RECL-...) on Red Hat OpenShift AI. The code is in this workspace; the map of the
repository, the conventions and the common changes are in `docs/code-guide.md`: read it first.

## The platform's tools

The MCP server "multi-agents" is the platform's MCP Gateway, called with the developer's OpenShift
token: it gives the tools of the developer's profile (a tool outside the profile is refused).
Use them to see the real data before changing the code: `list_claims`, `get_claim`,
`get_claim_statistics`, `list_tenders`, `list_reclamations`, `get_tracking`... They only read; the
names and identifiers of people come back masked. Never try to change a case or a decision through
them: the backend owns the decisions.

## Add or change an MCP tool

1. In `backend/mcp_servers/<name>_server/server.py`: an `async def` with `@tool(mcp)` that returns a
   dict. The docstring is what the model reads: say what the tool returns and give an example of
   each argument. Errors, JSON, timing and personal-data masking are done by the decorator; shared
   helpers are in `backend/mcp_servers/shared/` (`cases.py`, `db.py`).
2. Follow the list of `docs/code-guide.md` ("Add an MCP tool"): agent profile, `SERVER_TOOLS`,
   `frontend/src/lib/agents.ts`, `auth.agentTools` in `helm/multi-agents/values.yaml`, the catalog list
   `helm/multi-agents/files/catalog/mcp-tools.yaml`, and the access profiles that may call it.
3. A test in `backend/mcp_servers/tests/` (pytest, real PostgreSQL with the seed), in the style of
   the existing tests of the same server.

## Tests

The sandbox has no Python nor podman: do not run the tests, say which ones the developer runs.
They run in containers from the repository root:

```bash
podman compose -f backend/mcp_servers/tests/compose.yaml up --build --abort-on-container-exit --exit-code-from tests
podman compose -f backend/mcp_servers/tests/compose.yaml down -v
```

## Rules

* Code, comments and docs in English; comments say why, names say what.
* No secret, token, password, IP or real URL in a file: placeholders (`REPLACE_WITH_KEY`,
  `<apps-domain>`).
* Data (PDFs, documents) never goes into an image.
