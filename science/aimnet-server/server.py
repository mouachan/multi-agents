"""Reaction barriers computed with AIMNet2-rxn on CPU, served by OpenShift AI (KServe custom runtime).

The science MCP server calls it once per calculation: the whole calculation (optimisations, scan or
NEB) runs here, next to the model, which an optimisation calls hundreds of times.

    POST /v1/barrier   {"reaction", "method", "max_steps"?} -> barrier.compute() (barrier, reaction
                       energy, converged, steps, duration, model, published values and source)
    GET  /v1/catalogue the reactions and methods
    GET  /health       503 until the model is loaded
    GET  /metrics      Prometheus metrics, under the names the Models dashboard of OpenShift AI reads
                       (kserve_vllm:*: calculations running, waiting and finished, duration; label model_name,
                       the --served-model-name KServe passes): the token panels stay empty

MODEL_PATH: the weights the KServe storage-initializer put in /mnt/models.
"""
import argparse
import asyncio
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from prometheus_client import Counter, Gauge, Histogram, make_asgi_app
from pydantic import BaseModel

import barrier

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger("aimnet-server")

MODEL_PATH = os.getenv("MODEL_PATH", "/mnt/models/aimnet2_rxn_0.pt")
MODEL_VERSION = os.getenv("MODEL_VERSION", "aimnet2-rxn_0")
THREADS = int(os.getenv("OMP_NUM_THREADS", "4"))
NEB_MAX_STEPS = int(os.getenv("NEB_MAX_STEPS", "100"))     # ~10 s on 4 CPUs
SERVED_MODEL_NAME = os.getenv("SERVED_MODEL_NAME", "aimnet")

calculator = None
# One calculation at a time: PyTorch already uses every CPU of the pod
_calculation = threading.Lock()
RUNNING = Gauge("kserve_vllm:num_requests_running", "Calculations running", ["model_name"])
WAITING = Gauge("kserve_vllm:num_requests_waiting", "Calculations waiting", ["model_name"])
FINISHED = Counter("kserve_vllm:request_success", "Calculations finished", ["model_name", "finished_reason"])
LATENCY = Histogram("kserve_vllm:e2e_request_latency_seconds", "Calculation time, waiting included", ["model_name"],
                    buckets=(0.5, 1.0, 2.5, 5.0, 10.0, 20.0, 30.0, 60.0, 120.0))


def declare_series(model_name: str) -> None:
    """Every series at zero from the start: a replica without traffic still counts in the dashboard."""
    RUNNING.labels(model_name).set(0)
    WAITING.labels(model_name).set(0)
    for reason in ("stop", "error"):
        FINISHED.labels(model_name, reason)
    LATENCY.labels(model_name)


class BarrierRequest(BaseModel):
    reaction: str
    method: str
    max_steps: Optional[int] = None


def load() -> None:
    global calculator
    import torch
    from aimnet.calculators import AIMNet2Calculator
    torch.set_num_threads(THREADS)
    logger.info("Loading %s (%s threads)", MODEL_PATH, THREADS)
    model = AIMNet2Calculator(MODEL_PATH, device="cpu")
    # aimnet compiles its kernels (NVIDIA Warp) at the first evaluation (the first NEB on the cluster
    # took 27 s instead of ~10 s): done here, before /health says ready, not in a user's calculation
    from aimnet.calculators import AIMNet2ASE
    warm = barrier.REACTIONS["HCN->HNC"].reactant()
    warm.calc = AIMNet2ASE(model)
    started = time.monotonic()
    warm.get_forces()
    calculator = model
    logger.info("Model loaded, kernels compiled in %.1f s", time.monotonic() - started)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await asyncio.to_thread(load)
    yield


app = FastAPI(title="AIMNet2 reaction barriers", lifespan=lifespan)
app.mount("/metrics", make_asgi_app())


@app.get("/health")
def health():
    if calculator is None:
        return JSONResponse({"status": "loading", "model": MODEL_VERSION}, status_code=503)
    return {"status": "healthy", "model": MODEL_VERSION}


@app.get("/v1/catalogue")
def catalogue() -> Dict[str, Any]:
    return {"reactions": sorted(barrier.REACTIONS), "methods": ["neb", "scan"],
            "neb_max_steps": NEB_MAX_STEPS, "model": MODEL_VERSION}


def _ase_calculator():
    from aimnet.calculators import AIMNet2ASE
    return AIMNet2ASE(calculator)


@app.post("/v1/barrier")
def compute(request: BarrierRequest) -> Dict[str, Any]:
    if calculator is None:
        raise HTTPException(status_code=503, detail="The model is loading")
    started = time.monotonic()
    WAITING.labels(SERVED_MODEL_NAME).inc()
    with _calculation:
        WAITING.labels(SERVED_MODEL_NAME).dec()
        RUNNING.labels(SERVED_MODEL_NAME).inc()
        try:
            steps = min(request.max_steps or NEB_MAX_STEPS, NEB_MAX_STEPS)
            result = barrier.compute(request.reaction, request.method, _ase_calculator, MODEL_VERSION, max_steps=steps)
            FINISHED.labels(SERVED_MODEL_NAME, "error" if "error" in result else "stop").inc()
        except Exception:
            FINISHED.labels(SERVED_MODEL_NAME, "error").inc()
            raise
        finally:
            RUNNING.labels(SERVED_MODEL_NAME).dec()
            LATENCY.labels(SERVED_MODEL_NAME).observe(time.monotonic() - started)
    if "error" in result:
        raise HTTPException(status_code=400, detail=result)
    return result


if __name__ == "__main__":
    import uvicorn
    parser = argparse.ArgumentParser()
    parser.add_argument("--served-model-name", default=SERVED_MODEL_NAME,
                        help="label model_name of the metrics (KServe: the InferenceService name)")
    SERVED_MODEL_NAME = parser.parse_args().served_model_name
    declare_series(SERVED_MODEL_NAME)
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8080")))
