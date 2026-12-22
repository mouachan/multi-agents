"""MCP server of the scientific tools: reaction barriers computed by AIMNet2 on OpenShift AI.

The calculation runs in the aimnet-server predictor (KServe InferenceService, science/aimnet-server),
called once per tool call: the optimisations call the model hundreds of times, next to it. The
catalogue of reactions and methods is closed (no free input from the model).
"""
import os
from typing import Any, Dict, Literal

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse

from shared.server import create_mcp, serve
from shared.tools import ToolError, tool

mcp = create_mcp("science-server")

AIMNET_URL = os.getenv("AIMNET_URL", "http://aimnet-rxn-predictor:8080").rstrip("/")
TIMEOUT = float(os.getenv("AIMNET_TIMEOUT", "90"))


@tool(mcp, personal_data=False)
async def compute_reaction_barrier(reaction: Literal["HCN->HNC"], method: Literal["neb", "scan"]) -> Dict[str, Any]:
    """
    Compute the energy barrier of a chemical reaction with the AIMNet2-rxn machine-learned potential
    (CPU, energies in kcal/mol, without zero-point energy). Returns the barrier, the reaction energy,
    whether the calculation converged, the number of steps, the duration, the model version and the
    published reference values with their source. A result with "converged": false is not a result:
    its "warning" says so and another method must be used.

    Args:
        reaction: The reaction, from the catalogue: "HCN->HNC" (isomerisation of hydrogen cyanide)
        method: "neb" (nudged elastic band from an interpolated path, at most 100 steps) or "scan"
                (relaxed scan of the H-C-N angle, every point optimised)
    """
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(f"{AIMNET_URL}/v1/barrier", json={"reaction": reaction, "method": method})
    except httpx.HTTPError as e:
        raise ToolError(f"The AIMNet2 model server is unreachable: {type(e).__name__}") from e
    if response.status_code == 400:
        raise ToolError(f"Refused by the model server: {response.json().get('detail')}")
    if response.status_code == 503:
        raise ToolError("The AIMNet2 model is still loading, try again in a minute")
    response.raise_for_status()
    result = response.json()
    # the profile is for the charts, not for the model: only its size stays
    profile = result.pop("profile", None) or result.pop("profile_kcal_mol", None)
    if profile is not None:
        result["profile_points"] = len(profile)
    return result


async def health(_request: Request) -> JSONResponse:
    """Healthy without the model server (the tool then says it is unreachable or loading); no database."""
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            model = "ready" if (await client.get(f"{AIMNET_URL}/health")).status_code == 200 else "loading"
    except httpx.HTTPError:
        model = "unreachable"
    return JSONResponse({"status": "healthy", "service": mcp.name, "model": model})


if __name__ == "__main__":
    serve(mcp, health, database=False)
