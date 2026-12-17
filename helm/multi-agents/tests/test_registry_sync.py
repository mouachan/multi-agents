"""Tests of files/mlflow/registry_sync.py against an in-memory MLflow registry.

Run from the repository root, in a container:
    podman run --rm -v ./:/src:ro,Z -w /src registry.access.redhat.com/ubi9/python-312 \
      bash -c "pip install -q pytest pyyaml && python -m pytest -q -p no:cacheprovider helm/multi-agents/tests"
"""
import hashlib
import importlib.util
import os
import struct
import urllib.parse
from pathlib import Path

import pytest

CHART = Path(__file__).resolve().parents[1]
REPO = CHART.parents[1]
spec = importlib.util.spec_from_file_location("registry_sync", CHART / "files/mlflow/registry_sync.py")
rs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rs)


def reference_digest(root: Path) -> str:
    """compute_tree_digest of mlflow/genai/skill_content/digest.py (MLflow 3.17, OpenShift AI 3.6),
    on a directory: the job must give the digest a consumer computes on the pulled git tree."""
    entries = []
    for current, _, names in os.walk(root):
        for name in names:
            path = Path(current) / name
            entries.append((path.relative_to(root).as_posix(), path))
    entries.sort(key=lambda e: e[0].encode("utf-8"))
    hasher = hashlib.sha256()
    for rel, path in entries:
        data = path.read_bytes()
        hasher.update(struct.pack(">Q", len(rel.encode())))
        hasher.update(rel.encode())
        hasher.update(struct.pack(">Q", len(data)))
        hasher.update(data)
    return hasher.hexdigest()


class FakeMlflow:
    """The registry routes used by the job, with the behaviour of the MLflow 3.17 server: exact
    match reuse in bulk registration, semantic MCP versions, aliases, access endpoints."""

    def __init__(self):
        self.skills = {}        # name -> {"description", "tags", "aliases", "versions": [dict]}
        self.servers = {}       # name -> {"display_name", "description", "tags", "aliases", "versions", "endpoints"}
        self.calls = []
        self.next_endpoint = 1

    def call(self, method, path, body=None, query=None):
        self.calls.append((method, path))
        parts = [urllib.parse.unquote(p) for p in path.split("/")[1:]]
        if parts[:4] == ["api", "3.0", "mlflow", "skills"]:
            return self._skills(method, parts[4:], body)
        if parts[:4] == ["api", "3.0", "mlflow", "mcp-servers"]:
            return self._mcp(method, parts[4:], body)
        raise rs.ApiError(404, "ENDPOINT_NOT_FOUND", path)

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]

    # skills -------------------------------------------------------------------------------------
    def _skills(self, method, rest, body):
        if not rest:
            return {"skills": [], "next_page_token": None}
        if rest == ["bulk-register"]:
            out = []
            for d in body["skills"]:
                skill = self.skills.setdefault(d["name"], {"description": None, "tags": {}, "aliases": {}, "versions": []})
                key = (d["source"], d["ref"], d["subpath"], d["digest"])
                match = [v for v in skill["versions"] if v["key"] == key]
                if match:
                    out.append(match[-1])
                else:
                    v = {"name": d["name"], "version": len(skill["versions"]) + 1, "key": key, "status": d["status"]}
                    skill["versions"].append(v)
                    out.append(v)
            return {"skill_versions": out}
        skill = self.skills.get(rest[0])
        if skill is None:
            raise rs.ApiError(404, "RESOURCE_DOES_NOT_EXIST", rest[0])
        if len(rest) == 1 and method == "GET":
            return {"name": rest[0], "description": skill["description"], "tags": skill["tags"],
                    "aliases": [{"alias": a, "version": v} for a, v in skill["aliases"].items()]}
        if len(rest) == 1 and method == "PATCH":
            skill["description"] = body["description"]
            return {}
        if rest[1:] == ["tags"]:
            skill["tags"][body["key"]] = body["value"]
            return {}
        if rest[1:] == ["aliases"]:
            skill["aliases"][body["alias"]] = body["version"]
            return {}
        if rest[1] == "versions" and method == "PATCH":
            skill["versions"][int(rest[2]) - 1]["status"] = body["status"]
            return {}
        raise AssertionError(f"unexpected {method} {rest}")

    # MCP servers --------------------------------------------------------------------------------
    def _mcp(self, method, rest, body):
        if not rest and method == "POST":
            self.servers[body["name"]] = {"display_name": None, "description": body.get("description"), "tags": {},
                                          "aliases": {}, "versions": {}, "endpoints": []}
            return {"name": body["name"], "description": body.get("description"), "tags": {}}
        name, sub = rest[0], rest[1:]       # the client encodes the "/" of the name
        server = self.servers.get(name)
        if server is None:
            raise rs.ApiError(404, "RESOURCE_DOES_NOT_EXIST", name)
        if not sub and method == "GET":
            return {"name": name, "display_name": server["display_name"], "description": server["description"],
                    "tags": server["tags"]}
        if not sub and method == "PATCH":
            server.update(body)
            return {}
        if sub == ["tags"]:
            server["tags"][body["key"]] = body["value"]
            return {}
        if sub == ["versions"] and method == "GET":
            return {"mcp_server_versions": [{"version": v} for v in server["versions"]]}
        if sub == ["versions"] and method == "POST":
            version = body["server_json"]["version"]
            if version in server["versions"]:
                raise rs.ApiError(400, "RESOURCE_ALREADY_EXISTS", version)
            # the API answers unset fields as null
            tools = [{"title": None, "outputSchema": None, **t} for t in body["tools"]]
            server["versions"][version] = {"version": version, "server_json": body["server_json"],
                                           "status": body["status"], "tools": tools}
            return server["versions"][version]
        if sub[0] == "aliases" and method == "GET":
            if sub[1] not in server["aliases"]:
                raise rs.ApiError(404, "RESOURCE_DOES_NOT_EXIST", sub[1])
            return server["versions"][server["aliases"][sub[1]]]
        if sub == ["aliases"] and method == "POST":
            server["aliases"][body["alias"]] = body["version"]
            return {}
        if sub == ["endpoints"] and method == "GET":
            return {"mcp_access_endpoints": [dict(e) for e in server["endpoints"]]}
        if sub == ["endpoints"] and method == "POST":
            server["endpoints"].append({"id": f"ae-{self.next_endpoint}", "server_version": None, **body})
            self.next_endpoint += 1
            return server["endpoints"][-1]
        if sub[0] == "endpoints" and method == "PATCH":
            endpoint = next(e for e in server["endpoints"] if e["id"] == sub[1])
            endpoint.update(body)
            endpoint["server_version"] = None
            return endpoint
        if sub[0] == "endpoints" and method == "DELETE":
            server["endpoints"] = [e for e in server["endpoints"] if e["id"] != sub[1]]
            return {}
        raise AssertionError(f"unexpected {method} {rest}")


# ------------------------------------------------------------------------------------------ skills

def test_repository_skills_are_valid():
    skills = rs.load_skills(REPO / "skills")
    names = [s["name"] for s in skills]
    assert names == ["insurance-claim-decision", "postal-complaint-decision", "tender-bid-decision"]
    for skill in skills:
        assert skill["description"] and len(skill["description"]) < 300
        assert skill["digest"] == reference_digest(REPO / "skills" / skill["dir"])


def test_front_matter_reads_as_yaml():
    # MLflow reads the manifest with yaml.safe_load: the job's line parser must agree with it
    yaml = pytest.importorskip("yaml")
    for manifest in sorted((REPO / "skills").glob("*/SKILL.md")):
        text = manifest.read_text()
        expected = yaml.safe_load(rs.FRONT_MATTER.match(text).group(1))
        assert rs.front_matter(text) == {k: str(v) for k, v in expected.items()}


def test_digest_is_canonical(tmp_path):
    (tmp_path / "b").mkdir()
    (tmp_path / "SKILL.md").write_text("---\nname: x\n---\n")
    (tmp_path / "b" / "ref.md").write_bytes(b"\x00\x01data")
    (tmp_path / "a-b.md").write_text("z")
    files = {"b/ref.md": b"\x00\x01data", "a-b.md": b"z", "SKILL.md": b"---\nname: x\n---\n"}
    assert rs.tree_digest(files) == reference_digest(tmp_path)
    assert rs.tree_digest(files) != rs.tree_digest({**files, "a-b.md": b"y"})


def test_configmap_layout_is_read_through_links(tmp_path):
    # a ConfigMap volume: <key path> -> ..data/<key path>
    data = tmp_path / "..2026_12_17" / "skills" / "demo-skill"
    data.mkdir(parents=True)
    (data / "SKILL.md").write_text('---\nname: demo-skill\ndescription: "Does: things"\n---\n# Demo\n')
    (tmp_path / "..data").symlink_to("..2026_12_17")
    (tmp_path / "skills").symlink_to("..data/skills")
    skills = rs.load_skills(tmp_path / "skills")
    assert skills == [{"name": "demo-skill", "description": "Does: things", "dir": "demo-skill",
                       "digest": reference_digest(data)}]


@pytest.mark.parametrize("text, error", [
    ("---\nname: Other\n---\n", "invalid skill name"),
    ("---\nname: other-name\n---\n", "differs from its directory"),
    ("no front matter\n", "invalid skill name"),
])
def test_invalid_manifests(tmp_path, text, error):
    (tmp_path / "my-skill").mkdir()
    (tmp_path / "my-skill" / "SKILL.md").write_text(text)
    with pytest.raises(ValueError, match=error):
        rs.load_skills(tmp_path)


def test_skills_sync_is_idempotent():
    api = FakeMlflow()
    skills = rs.load_skills(REPO / "skills")
    assert rs.sync_skills(api, skills, "https://git.example.com/demo.git", "main", "skills", "production", True) == 0
    claim = api.skills["insurance-claim-decision"]
    assert claim["versions"][0]["key"][2] == "skills/insurance-claim-decision"
    assert claim["aliases"] == {"production": 1}
    assert claim["description"].startswith("Decide an insurance claim")
    assert claim["tags"] == {"app": "multi-agents"}

    api.calls.clear()
    assert rs.sync_skills(api, skills, "https://git.example.com/demo.git", "main", "skills", "production", True) == 0
    assert api.writes() == [("POST", "/api/3.0/mlflow/skills/bulk-register")]   # reused versions only


def test_changed_skill_moves_the_alias_unless_promotion_is_off():
    api = FakeMlflow()
    skills = rs.load_skills(REPO / "skills")
    rs.sync_skills(api, skills, "https://git.example.com/demo.git", "main", "skills", "production", True)
    changed = [dict(s, digest="0" * 64) if s["name"] == "tender-bid-decision" else s for s in skills]

    rs.sync_skills(api, changed, "https://git.example.com/demo.git", "main", "skills", "production", False)
    assert api.skills["tender-bid-decision"]["aliases"] == {"production": 1}      # kept: promoted by hand
    rs.sync_skills(api, changed, "https://git.example.com/demo.git", "main", "skills", "production", True)
    assert api.skills["tender-bid-decision"]["aliases"] == {"production": 2}
    assert api.skills["postal-complaint-decision"]["aliases"] == {"production": 1}


def test_reused_draft_version_is_activated():
    api = FakeMlflow()
    skills = rs.load_skills(REPO / "skills")[:1]
    rs.sync_skills(api, skills, "https://git.example.com/demo.git", "main", "skills", "production", True)
    api.skills[skills[0]["name"]]["versions"][0]["status"] = "draft"
    rs.sync_skills(api, skills, "https://git.example.com/demo.git", "main", "skills", "production", True)
    assert api.skills[skills[0]["name"]]["versions"][0]["status"] == "active"


# --------------------------------------------------------------------------------------------- MCP

TOOLS = {"claims": [{"name": "get_claim", "description": "A claim.", "accessType": "read_only",
                     "parameters": [{"name": "claim_id", "type": "string", "description": "The claim number",
                                     "required": True}]}],
         "ocr": [{"name": "ocr_document", "description": "OCR.", "accessType": "read_write", "parameters": []}]}
SPEC = {"name": "multi-agents/mcp-gateway", "title": "Multi-agents MCP Gateway", "description": "Tools.",
        "url": "https://mcp-gateway.example.com/mcp", "transport": "streamable-http", "tools": TOOLS}


def test_tool_entries():
    assert rs.tool_entries(TOOLS) == [
        {"name": "get_claim", "description": "A claim.", "annotations": {"readOnlyHint": True},
         "inputSchema": {"type": "object", "required": ["claim_id"],
                         "properties": {"claim_id": {"type": "string", "description": "The claim number"}}}},
        {"name": "ocr_document", "description": "OCR.", "annotations": {"readOnlyHint": False},
         "inputSchema": {"type": "object", "properties": {}}}]


def test_mcp_registration_is_idempotent():
    api = FakeMlflow()
    assert rs.sync_mcp(api, SPEC, "production") == 0
    server = api.servers["multi-agents/mcp-gateway"]
    assert server["display_name"] == "Multi-agents MCP Gateway"
    assert server["aliases"] == {"production": "1.0.0"}
    version = server["versions"]["1.0.0"]
    assert version["status"] == "active"
    assert version["server_json"]["remotes"] == [{"type": "streamable-http", "url": SPEC["url"]}]
    assert server["endpoints"] == [{"id": "ae-1", "server_version": None, "url": SPEC["url"],
                                    "transport_type": "streamable-http", "server_alias": "production"}]
    assert ("POST", "/api/3.0/mlflow/mcp-servers/multi-agents%2Fmcp-gateway/versions") in api.calls

    api.calls.clear()
    assert rs.sync_mcp(api, SPEC, "production") == 0
    assert api.writes() == []


def test_mcp_change_bumps_the_version_and_reconciles_the_endpoint():
    api = FakeMlflow()
    rs.sync_mcp(api, SPEC, "production")
    server = api.servers["multi-agents/mcp-gateway"]
    server["endpoints"].append({"id": "ae-x", "url": "https://other.example.com/mcp", "server_version": "1.0.0",
                                "transport_type": "sse", "server_alias": None})
    moved = dict(SPEC, url="https://mcp-gateway.new.example.com/mcp",
                 tools=dict(TOOLS, tracking=[{"name": "get_tracking", "accessType": "read_only"}]))
    assert rs.sync_mcp(api, moved, "production") == 0
    assert server["aliases"] == {"production": "1.0.1"}
    assert [t["name"] for t in server["versions"]["1.0.1"]["tools"]] == ["get_claim", "get_tracking", "ocr_document"]
    assert server["endpoints"] == [{"id": "ae-1", "server_version": None, "url": moved["url"],
                                    "transport_type": "streamable-http", "server_alias": "production"}]


def test_next_version_skips_numbers_taken_by_deleted_versions():
    api = FakeMlflow()
    rs.sync_mcp(api, SPEC, "production")
    server = api.servers["multi-agents/mcp-gateway"]
    server["versions"]["1.0.1"] = {"version": "1.0.1", "status": "deleted", "server_json": {}, "tools": []}
    real_get = api.call

    def hide_deleted(method, path, body=None, query=None):
        result = real_get(method, path, body, query)
        if method == "GET" and path.endswith("/versions"):
            result = {"mcp_server_versions": [v for v in result["mcp_server_versions"] if v["version"] != "1.0.1"]}
        return result

    api.call = hide_deleted
    assert rs.sync_mcp(api, dict(SPEC, description="New."), "production") == 0
    assert server["aliases"] == {"production": "1.0.2"}


def test_mcp_failure_is_reported():
    class Broken(FakeMlflow):
        def call(self, method, path, body=None, query=None):
            raise rs.ApiError(403, "PERMISSION_DENIED", "no")

    assert rs.sync_mcp(Broken(), SPEC, "production") == 1


def test_api_error_shapes():
    assert rs.missing(rs.ApiError(404, "", "x"))
    assert rs.missing(rs.ApiError(400, "RESOURCE_DOES_NOT_EXIST", "x"))
    assert rs.next_version([]) == "1.0.0"
    assert rs.next_version(["1.0.9", "1.2.0", "0.9.0"]) == "1.2.1"
