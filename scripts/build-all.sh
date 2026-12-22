#!/bin/bash
set -euo pipefail

# =============================================================================
# Build & Push every image the Helm chart deploys, with ONE tag
# Usage: ./scripts/build-all.sh [--push] [--no-cache]
#   IMAGE_TAG   default: global.imageTag of helm/multi-agents/values.yaml (the chart's tag)
#   QUAY_REPO   default: quay.io/mouachan/multi-agents (global.imageRegistry)
# With --push, each image is removed locally once pushed.
# =============================================================================

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "${ROOT}"

CHART_TAG="$(sed -n 's/^  imageTag:[[:space:]]*"\{0,1\}\([^"[:space:]]*\)"\{0,1\}.*/\1/p' helm/multi-agents/values.yaml | head -n1)"
REGISTRY="${QUAY_REPO:-quay.io/mouachan/multi-agents}"
TAG="${IMAGE_TAG:-${CHART_TAG}}"
PLATFORM="${BUILD_PLATFORM:-linux/amd64}"
[ -n "${TAG}" ] || { echo "No tag: set IMAGE_TAG or global.imageTag in helm/multi-agents/values.yaml"; exit 1; }
if [ "${TAG}" != "${CHART_TAG}" ]; then
  echo "NOTE: tag ${TAG} differs from the chart's global.imageTag (${CHART_TAG}): deploy it with --set global.imageTag=${TAG}"
fi

PUSH=false
NO_CACHE=""
for arg in "$@"; do
  case "$arg" in
    --push) PUSH=true ;;
    --no-cache) NO_CACHE="--no-cache" ;;
  esac
done

echo "============================================"
echo "  Multi-Agents — Build All Images"
echo "  Registry : ${REGISTRY}"
echo "  Tag      : ${TAG}"
echo "  Platform : ${PLATFORM}"
echo "  Push     : ${PUSH}"
echo "============================================"
echo ""

FAILED=()
BUILT=()

build_image() {
  local name="$1"
  local context="$2"
  local containerfile="$3"
  local build_args="${4:-}"
  local full="${REGISTRY}/${name}:${TAG}"

  echo "──────────────────────────────────────"
  echo "▶ Building ${name}  →  ${full}"
  echo "  context: ${context}"
  echo "  file:    ${containerfile}"
  echo "──────────────────────────────────────"

  # shellcheck disable=SC2086
  if podman build ${NO_CACHE} ${build_args} --platform "${PLATFORM}" -t "${full}" -f "${containerfile}" "${context}"; then
    BUILT+=("${name}")
    echo "✓ ${name} built successfully"
    if [ "${PUSH}" = true ]; then
      echo "  Pushing ${full} ..."
      if podman push "${full}"; then
        echo "  ✓ pushed"
        podman rmi "${full}" >/dev/null && echo "  ✓ local image removed"
      else
        echo "  ✗ push failed"
        FAILED+=("${name}:push")
      fi
    fi
  else
    echo "✗ ${name} build FAILED"
    FAILED+=("${name}:build")
  fi
  echo ""
}

# ----- Backend -----
build_image "backend" \
  "backend" \
  "backend/Containerfile"

# ----- Frontend (multi-stage: npm build inside the image) -----
build_image "frontend" \
  "frontend" \
  "frontend/Containerfile"

# ----- Data-init job -----
build_image "data-init" \
  "data-init" \
  "data-init/Containerfile"

# ----- GLiNER server (person names for the NeMo rails, guardrails.gliner) -----
build_image "gliner-server" \
  "guardrails/gliner-server" \
  "guardrails/gliner-server/Containerfile"

# ----- AIMNet2 server (reaction barriers for the science MCP server, science.aimnet) -----
build_image "aimnet-server" \
  "science/aimnet-server" \
  "science/aimnet-server/Containerfile"

# ----- MCP Servers -----
build_image "ocr-server" \
  "backend/mcp_servers" \
  "backend/mcp_servers/ocr_server/Containerfile"      # copies shared/ like the other MCP servers

for srv in rag claims tenders postal tracking sandbox_exec science memory; do
  build_image "${srv//_/-}-server" \
    "backend/mcp_servers" \
    "backend/mcp_servers/${srv}_server/Containerfile"
done

# ----- A2A Agents (one Containerfile, agent selected by build arg) -----
for agent in claims tenders postal science; do
  build_image "${agent}-agent" \
    "." \
    "agents/Containerfile" \
    "--build-arg AGENT=${agent}-agent"
done

# ----- Summary -----
echo ""
echo "============================================"
echo "  Build Summary"
echo "============================================"
echo "  Built : ${#BUILT[@]}"
for name in "${BUILT[@]}"; do
  echo "    ✓ ${name}"
done

if [ ${#FAILED[@]} -gt 0 ]; then
  echo ""
  echo "  FAILED : ${#FAILED[@]}"
  for name in "${FAILED[@]}"; do
    echo "    ✗ ${name}"
  done
  exit 1
fi

echo ""
echo "All images built with tag ${TAG}"
if [ "${PUSH}" = true ]; then
  echo "All images pushed to ${REGISTRY}"
fi
