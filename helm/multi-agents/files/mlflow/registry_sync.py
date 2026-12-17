"""Register the demo's agent skills and its MCP Gateway in the MLflow registries of OpenShift AI 3.6.

Run by the PostSync / post-upgrade job mlflow-registry-sync (templates/mlflow/registry-sync.yaml):
    python /opt/registry-sync/registry_sync.py
Standard library only: it runs in any Python 3.9+ image, the chart mounts it from a ConfigMap.

Skill Registry (Technology Preview, REST /api/3.0/mlflow/skills): every <dir>/SKILL.md under
SKILLS_DIR (the repository's skills/ directory, rendered into the ConfigMap) is registered as a git
source - SKILLS_GIT_URL at SKILLS_GIT_REF, subpath SKILLS_GIT_PATH/<dir> - with POST /bulk-register,
the documented registration of a client-prepared batch of git skills. The client computes the content
digest (same algorithm as mlflow.genai.skill_content.digest); the registry reuses the version whose
source and digest match exactly, so an unchanged skill keeps its version and a changed one gets the
next. The skill's description comes from its SKILL.md (the server never reads the content), the
alias SKILL_ALIAS points to the synced version (SKILL_PROMOTE=false: only when it does not exist yet).

MCP Registry (Technology Preview, REST /api/3.0/mlflow/mcp-servers, not documented in 3.6: the
request shapes are those of the MLflow 3.17 server of OpenShift AI 3.6): one server, the MCP Gateway
of MCP_SERVER_FILE, with a version (server.json + its tools) per content change (semantic version,
patch bumped), the alias MCP_ALIAS on it and one access endpoint (the gateway URL) bound to the
alias. Only active servers with an access endpoint are listed by the AI asset endpoints page and the
playground ("Registered"); the endpoint URL equals the one of the gen-ai-aa-mcp-servers ConfigMap, so
the registry entry replaces that entry. The chart owns the entry: other endpoints are removed.

Authorization: the pod's ServiceAccount token, workspace = namespace (X-MLflow-Workspace); the
Role mlflow-registry-sync grants get/list/create/update on skills and mcpservers.
"""
import hashlib
import json
import logging
import os
import re
import ssl
import struct
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("registry-sync")

SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
SKILLS_API = "/api/3.0/mlflow/skills"
MCP_API = "/api/3.0/mlflow/mcp-servers"
MANIFEST = "SKILL.md"
# Skill names: 1-64 lowercase letters, digits and single hyphens, no hyphen at either end
SKILL_NAME = re.compile(r"^(?=.{1,64}$)[a-z0-9]+(?:-[a-z0-9]+)*$")
FRONT_MATTER = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)")
FIRST_VERSION = "1.0.0"


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"HTTP {status} {code}: {message}")
        self.status, self.code = status, code


class Api:
    """JSON client of the MLflow REST API (registry routes), authenticated as the pod."""

    def __init__(self, base: str, workspace: str, token: str, cafile: Optional[str] = None,
                 timeout: int = 30):
        self.base = base.rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}", "X-MLflow-Workspace": workspace,
                        "Content-Type": "application/json", "Accept": "application/json"}
        self.context = ssl.create_default_context(cafile=cafile)
        self.timeout = timeout

    def call(self, method: str, path: str, body: Any = None, query: Optional[Dict[str, Any]] = None) -> Any:
        url = self.base + path + (f"?{urllib.parse.urlencode(query, doseq=True)}" if query else "")
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(url, data=data, method=method, headers=self.headers)
        try:
            with urllib.request.urlopen(request, context=self.context, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                err = json.loads(raw)
            except ValueError:
                err = {}
            # MLflow errors: {"error_code", "message"}; unknown routes: {"error": {"code", "message"}}
            nested = err.get("error") if isinstance(err.get("error"), dict) else {}
            raise ApiError(e.code, err.get("error_code") or nested.get("code") or "",
                           err.get("message") or nested.get("message") or raw[:300].decode(errors="replace"))
        return json.loads(raw) if raw else {}


def segment(value: str) -> str:
    """A path parameter, "/" included, encoded as the MLflow clients do (MCP names hold a "/")."""
    return urllib.parse.quote(value, safe="")


def missing(error: ApiError) -> bool:
    return error.status == 404 or error.code == "RESOURCE_DOES_NOT_EXIST"


# ----------------------------------------------------------------------------------------- skills

def read_tree(root: Path) -> Dict[str, bytes]:
    """Regular files under root by POSIX relative path. Followed links: a ConfigMap volume is a tree
    of links into its ..data directory, whose own entries are skipped."""
    files = {}
    for current, dirs, names in os.walk(root, followlinks=True):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".."))
        for name in names:
            if name.startswith(".."):
                continue
            path = Path(current) / name
            files[path.relative_to(root).as_posix()] = path.read_bytes()
    return files


def tree_digest(files: Dict[str, bytes]) -> str:
    """Content digest of a skill tree, the algorithm of the MLflow client (compute_tree_digest):
    files sorted by the UTF-8 bytes of their NFC path, each hashed as length-framed path and content
    (unsigned 8-byte big-endian lengths). Paths and contents only: the same tree fetched from git
    by a consumer gives the same digest, which MLflow checks when the skill is pulled."""
    hasher = hashlib.sha256()
    for path, content in sorted(((unicodedata.normalize("NFC", p), c) for p, c in files.items()),
                                key=lambda item: item[0].encode("utf-8")):
        encoded = path.encode("utf-8")
        hasher.update(struct.pack(">Q", len(encoded)))
        hasher.update(encoded)
        hasher.update(struct.pack(">Q", len(content)))
        hasher.update(content)
    return hasher.hexdigest()


def front_matter(text: str) -> Dict[str, str]:
    """The top-level scalar fields of a SKILL.md front matter (name, description: one line each)."""
    match = FRONT_MATTER.match(text.lstrip("﻿"))
    if not match:
        return {}
    fields = {}
    for line in match.group(1).splitlines():
        if not line or line[0] in " \t#" or ":" not in line:
            continue
        key, _, value = line.partition(":")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        fields[key.strip()] = value
    return fields


def load_skills(root: Path) -> List[Dict[str, Any]]:
    """One entry per <dir>/SKILL.md under root: name and description of its front matter, the
    files of the directory and their digest. The name must be the directory name (the registry
    subpath), so that the git tree and the registry entry cannot drift apart."""
    tree = read_tree(root)
    dirs = sorted({path.split("/", 1)[0] for path in tree if path.endswith("/" + MANIFEST) and path.count("/") == 1})
    skills = []
    for directory in dirs:
        files = {path.split("/", 1)[1]: content for path, content in tree.items() if path.startswith(directory + "/")}
        fields = front_matter(files[MANIFEST].decode("utf-8"))
        name = fields.get("name", "")
        if not SKILL_NAME.match(name):
            raise ValueError(f"{directory}/{MANIFEST}: invalid skill name {name!r}")
        if name != directory:
            raise ValueError(f"{directory}/{MANIFEST}: name {name!r} differs from its directory")
        skills.append({"name": name, "description": fields.get("description") or None,
                       "dir": directory, "digest": tree_digest(files)})
    return skills


def sync_skills(api: Api, skills: List[Dict[str, Any]], git_url: str, git_ref: str, git_path: str,
                alias: str, promote: bool) -> int:
    """Register the skills from git in one transaction, then their description, tag and alias.
    Returns the number of failures."""
    if not skills:
        logger.warning("skills: no SKILL.md found, nothing to register")
        return 0
    batch = {"organization": "", "skills": [{
        "name": s["name"], "source_type": "git", "source": git_url, "ref": git_ref or None,
        "subpath": "/".join(p for p in (git_path.strip("/"), s["dir"]) if p),
        "digest": s["digest"], "status": "active"} for s in skills]}
    try:
        versions = api.call("POST", f"{SKILLS_API}/bulk-register", batch).get("skill_versions", [])
    except ApiError as e:
        logger.error("skills: bulk registration of %d skills FAILED (nothing registered): %s", len(skills), e)
        return len(skills)
    failures = 0
    for skill, version in zip(skills, versions):
        name, number = skill["name"], int(version["version"])
        try:
            path = f"{SKILLS_API}/{segment(name)}"
            if version.get("status") != "active":
                # a reused version keeps its status: the synced content must be the live one
                api.call("PATCH", f"{path}/versions/{number}", {"status": "active"})
            current = api.call("GET", path)
            if skill["description"] and current.get("description") != skill["description"]:
                api.call("PATCH", path, {"description": skill["description"]})
            if (current.get("tags") or {}).get("app") != "multi-agents":
                api.call("POST", f"{path}/tags", {"key": "app", "value": "multi-agents"})
            aliases = {a["alias"]: int(a["version"]) for a in current.get("aliases") or []}
            if aliases.get(alias) != number and (promote or alias not in aliases):
                api.call("POST", f"{path}/aliases", {"alias": alias, "version": number})
                logger.info("skill %-28s v%d (digest %s...) @%s -> v%d", name, number, skill["digest"][:12], alias, number)
            else:
                logger.info("skill %-28s v%d (digest %s...) @%s = v%s", name, number, skill["digest"][:12],
                            alias, aliases.get(alias))
        except ApiError as e:
            failures += 1
            logger.error("skill %-28s FAILED: %s", name, e)
    return failures


# -------------------------------------------------------------------------------------- MCP server

def tool_entries(tools_by_server: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """MCP tool definitions (name, description, inputSchema, annotations) from the catalog lists of
    the chart (files/catalog/mcp-tools.yaml), sorted by name."""
    entries = []
    for server in sorted(tools_by_server):
        for tool in tools_by_server[server] or []:
            properties, required = {}, []
            for p in tool.get("parameters") or []:
                properties[p["name"]] = {k: v for k, v in (("type", p.get("type")), ("description", p.get("description"))) if v}
                if p.get("required"):
                    required.append(p["name"])
            schema: Dict[str, Any] = {"type": "object", "properties": properties}
            if required:
                schema["required"] = required
            entries.append({"name": tool["name"], "description": tool.get("description", ""), "inputSchema": schema,
                            "annotations": {"readOnlyHint": tool.get("accessType") == "read_only"}})
    return sorted(entries, key=lambda t: t["name"])


def server_json(spec: Dict[str, Any], version: str) -> Dict[str, Any]:
    """server.json of the MCP registry format: one remote, the gateway."""
    doc = {"name": spec["name"], "version": version, "title": spec.get("title"),
           "description": spec.get("description"),
           "remotes": [{"type": spec.get("transport", "streamable-http"), "url": spec["url"]}]}
    return {k: v for k, v in doc.items() if v is not None}


def pruned(value: Any) -> Any:
    """Without null fields (the API returns unset fields as null)."""
    if isinstance(value, dict):
        return {k: pruned(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [pruned(v) for v in value]
    return value


def same_content(version: Dict[str, Any], doc: Dict[str, Any], tools: List[Dict[str, Any]]) -> bool:
    stored = {k: v for k, v in pruned(version.get("server_json") or {}).items() if k != "version"}
    wanted = {k: v for k, v in doc.items() if k != "version"}
    stored_tools = sorted(pruned(version.get("tools") or []), key=lambda t: t.get("name", ""))
    return stored == wanted and stored_tools == tools and version.get("status") == "active"


def semver(value: str) -> Tuple[int, int, int]:
    match = SEMVER.match(value or "")
    return tuple(int(x) for x in match.groups()) if match else (0, 0, 0)  # type: ignore[return-value]


def next_version(existing: List[str]) -> str:
    if not existing:
        return FIRST_VERSION
    major, minor, patch = max(semver(v) for v in existing)
    return f"{major}.{minor}.{patch + 1}"


def sync_mcp(api: Api, spec: Dict[str, Any], alias: str) -> int:
    """The MCP Gateway entry: parent, version (new only when the content changed), alias, endpoint.
    Returns the number of failures (0 or 1)."""
    name = spec["name"]
    path = f"{MCP_API}/{segment(name)}"
    tools = tool_entries(spec.get("tools") or {})
    try:
        try:
            server = api.call("GET", path)
        except ApiError as e:
            if not missing(e):
                raise
            server = api.call("POST", MCP_API, {"name": name, "description": spec.get("description")})
            logger.info("mcp %s: created", name)
        changes = {k: spec.get(src) for k, src in (("display_name", "title"), ("description", "description"))
                   if spec.get(src) and server.get(k) != spec.get(src)}
        if changes:
            api.call("PATCH", path, changes)
        if (server.get("tags") or {}).get("app") != "multi-agents":
            api.call("POST", f"{path}/tags", {"key": "app", "value": "multi-agents"})

        try:
            current = api.call("GET", f"{path}/aliases/{segment(alias)}")
        except ApiError as e:
            if not missing(e):
                raise
            current = None
        doc = server_json(spec, "0.0.0")
        if current and same_content(current, doc, tools):
            version = current["version"]
            logger.info("mcp %s: unchanged (v%s, %d tools)", name, version, len(tools))
        else:
            existing = [v["version"] for v in api.call("GET", f"{path}/versions").get("mcp_server_versions", [])]
            version = next_version(existing)
            for _ in range(5):
                try:
                    api.call("POST", f"{path}/versions", {"server_json": server_json(spec, version),
                                                         "status": "active", "tools": tools})
                    break
                except ApiError as e:
                    # a deleted version keeps its number: take the next one
                    if e.code != "RESOURCE_ALREADY_EXISTS":
                        raise
                    version = next_version([version])
            else:
                raise RuntimeError(f"no free version number after {version}")
            logger.info("mcp %s: registered v%s (%d tools)", name, version, len(tools))
        if not current or current.get("version") != version:
            api.call("POST", f"{path}/aliases", {"alias": alias, "version": version})
            logger.info("mcp %s: @%s -> v%s", name, alias, version)

        endpoints = api.call("GET", f"{path}/endpoints").get("mcp_access_endpoints", [])
        keep = next((e for e in endpoints if e.get("url") == spec["url"]), endpoints[0] if endpoints else None)
        wanted = {"url": spec["url"], "transport_type": spec.get("transport", "streamable-http"), "server_alias": alias}
        if keep is None:
            api.call("POST", f"{path}/endpoints", wanted)
            logger.info("mcp %s: endpoint %s (@%s) created", name, spec["url"], alias)
        elif any(keep.get(k) != v for k, v in wanted.items()):
            # setting server_alias clears a pinned server_version
            api.call("PATCH", f"{path}/endpoints/{segment(keep['id'])}", wanted)
            logger.info("mcp %s: endpoint %s (@%s) updated", name, spec["url"], alias)
        for other in endpoints:
            if keep is not None and other["id"] != keep["id"]:
                # the dashboard uses the first endpoint only: the chart's one must be alone
                api.call("DELETE", f"{path}/endpoints/{segment(other['id'])}")
                logger.info("mcp %s: endpoint %s removed", name, other.get("url"))
        return 0
    except (ApiError, RuntimeError) as e:
        logger.error("mcp %s FAILED: %s", name, e)
        return 1


# ------------------------------------------------------------------------------------------- main

def wait_for_mlflow(api: Api, attempts: int = 30, delay: float = 10) -> bool:
    for attempt in range(1, attempts + 1):
        try:
            api.call("GET", SKILLS_API, query={"max_results": 1})
            return True
        except ApiError as e:
            if e.status in (401, 403):
                logger.error("MLflow refused the ServiceAccount (%s): check the Role mlflow-registry-sync", e)
                return False
            if e.status == 404:
                logger.error("MLflow has no Skill Registry API (%s): OpenShift AI 3.6 is required", e)
                return False
            logger.info("Waiting for MLflow (%d/%d): %s", attempt, attempts, e)
        except OSError as e:
            logger.info("Waiting for MLflow (%d/%d): %s", attempt, attempts, e)
        time.sleep(delay)
    logger.error("MLflow not reachable")
    return False


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    uri = os.getenv("MLFLOW_TRACKING_URI", "")
    if not uri:
        logger.error("MLFLOW_TRACKING_URI is not set")
        return 1
    workspace = os.getenv("MLFLOW_WORKSPACE") or (SA_DIR / "namespace").read_text().strip()
    ca = SA_DIR / "service-ca.crt"
    api = Api(uri, workspace, (SA_DIR / "token").read_text().strip(), str(ca) if ca.exists() else None)
    if not wait_for_mlflow(api):
        return 1

    failures = 0
    skills_dir = os.getenv("SKILLS_DIR", "")
    if skills_dir:
        git_url = os.getenv("SKILLS_GIT_URL", "")
        if not git_url:
            logger.warning("skills: no git URL (mlflow.skills.git.url, rhoaiCatalog.repository.url): skipped")
        else:
            skills = load_skills(Path(skills_dir))
            failures += sync_skills(api, skills, git_url, os.getenv("SKILLS_GIT_REF", ""),
                                    os.getenv("SKILLS_GIT_PATH", "skills"), os.getenv("SKILL_ALIAS", "production"),
                                    os.getenv("SKILL_PROMOTE", "true").lower() == "true")
    mcp_file = os.getenv("MCP_SERVER_FILE", "")
    if mcp_file:
        spec = json.loads(Path(mcp_file).read_text())
        failures += sync_mcp(api, spec, os.getenv("MCP_ALIAS", "production"))
    logger.info("Registry sync done: %d failures", failures)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
