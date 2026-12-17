"""Compare the MaaS chat models with EvalHub: one evaluation job per model, same benchmark, same
MLflow experiment, then wait for the results.

Run by the jobs created from the suspended CronJob evalhub-model-comparison
(templates/evalhub/model-comparison.yaml), on demand only:
    oc create job --from=cronjob/evalhub-model-comparison evalhub-model-comparison-$(date +%H%M)
Standard library only, mounted from a ConfigMap.

EvalHub REST API (OpenShift AI 3.6 Develop guide): POST /api/v1/evaluations/jobs with the model
(OpenAI-compatible URL, served name, auth.secret_ref = a Secret with key api-key), the benchmarks
(provider_id, id, parameters) and the MLflow experiment; GET /api/v1/evaluations/jobs/<id> for
status.state and the results. Requests carry the pod's ServiceAccount token and X-Tenant = the
namespace (the operator binds evalhub-tenant-admin to every ServiceAccount of a single-tenant
instance, the chart binds evalhub-user to this one). The URL is the EvalHub Route, read from the
Kubernetes API (EVALHUB_URL overrides it).

Environment: EVALHUB_NAME (Route name), JOBS_FILE (the job requests, one per model, rendered by the
chart), RUN_ID (suffix of the job names, default the pod's start time), EVALHUB_TLS_VERIFY,
TIMEOUT_SECONDS, POLL_SECONDS.
"""
import json
import logging
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("evalhub-compare")

SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
JOBS_API = "/api/v1/evaluations/jobs"
DONE = {"completed", "failed", "cancelled", "partially_failed"}

Http = Callable[[str, str, Optional[Dict[str, Any]]], Dict[str, Any]]


def http_client(token: str, tenant: str, context: ssl.SSLContext, timeout: int = 60) -> Http:
    def call(method: str, url: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        if tenant:
            headers["X-Tenant"] = tenant
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, context=context, timeout=timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{method} {url}: HTTP {e.code} {e.read()[:500].decode(errors='replace')}") from None
        return json.loads(raw) if raw else {}
    return call


def evalhub_url(kube: Http, namespace: str, name: str) -> str:
    """https://<host> of the EvalHub Route (the operator creates it with the instance)."""
    route = kube("GET", f"https://kubernetes.default.svc/apis/route.openshift.io/v1/namespaces/{namespace}/routes/{name}", None)
    return f"https://{route['spec']['host']}"


def job_requests(jobs: List[Dict[str, Any]], run_id: str) -> List[Dict[str, Any]]:
    """The chart's job requests with a unique name per run (the MLflow runs are named after them)."""
    return [dict(job, name=f"{job['name']}-{run_id}") for job in jobs]


def job_id(resource: Dict[str, Any]) -> str:
    return (resource.get("resource") or {}).get("id") or resource.get("id") or ""


def job_state(resource: Dict[str, Any]) -> str:
    status = resource.get("status")
    state = status.get("state") if isinstance(status, dict) else status
    return str(state or resource.get("state") or "unknown").lower()


def summary(resource: Dict[str, Any]) -> str:
    """One line per job: state, scores of the benchmarks when the result holds them, MLflow link."""
    results = resource.get("results") or {}
    parts = [job_state(resource)]
    for bench in results.get("benchmarks") or []:
        if isinstance(bench, dict):
            metrics = bench.get("metrics") or {}
            score = bench.get("score", bench.get("primary_score"))
            shown = score if score is not None else json.dumps(metrics, sort_keys=True)[:200]
            parts.append(f"{bench.get('id') or bench.get('benchmark_id')}: {shown}")
    if results.get("mlflow_experiment_url"):
        parts.append(f"MLflow: {results['mlflow_experiment_url']}")
    return " | ".join(str(p) for p in parts)


def run(call: Http, base: str, jobs: List[Dict[str, Any]], timeout: float, poll: float,
        sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> int:
    health = call("GET", f"{base}/api/v1/health", None)
    logger.info("EvalHub %s: %s", base, health.get("status", health))
    submitted = {}
    for request in jobs:
        resource = call("POST", f"{base}{JOBS_API}", request)
        submitted[request["name"]] = job_id(resource)
        logger.info("submitted %s (model %s, %s) -> job %s", request["name"], request["model"]["name"],
                    ", ".join(f"{b['provider_id']}/{b['id']}" for b in request["benchmarks"]), submitted[request["name"]])
    deadline = clock() + timeout
    final: Dict[str, Dict[str, Any]] = {}
    while len(final) < len(submitted):
        for name, jid in submitted.items():
            if name in final:
                continue
            resource = call("GET", f"{base}{JOBS_API}/{jid}", None)
            if job_state(resource) in DONE:
                final[name] = resource
                logger.info("%s: %s", name, summary(resource))
        if len(final) < len(submitted):
            if clock() > deadline:
                logger.error("timeout: %s still running", ", ".join(n for n in submitted if n not in final))
                return 1
            sleep(poll)
    failed = [n for n, r in final.items() if job_state(r) != "completed"]
    if failed:
        logger.error("not completed: %s (evalhub eval status <job_id>, oc get events)", ", ".join(failed))
    return 1 if failed else 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    namespace = (SA_DIR / "namespace").read_text().strip()
    token = (SA_DIR / "token").read_text().strip()
    kube = http_client(token, "", ssl.create_default_context(cafile=str(SA_DIR / "ca.crt")))
    base = os.getenv("EVALHUB_URL") or evalhub_url(kube, namespace, os.getenv("EVALHUB_NAME", "evalhub"))
    context = ssl.create_default_context()
    if os.getenv("EVALHUB_TLS_VERIFY", "true").lower() != "true":
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    jobs = job_requests(json.loads(Path(os.environ["JOBS_FILE"]).read_text()),
                        os.getenv("RUN_ID") or time.strftime("%Y%m%d-%H%M%S"))
    return run(http_client(token, namespace, context), base.rstrip("/"), jobs,
               float(os.getenv("TIMEOUT_SECONDS", "5400")), float(os.getenv("POLL_SECONDS", "30")))


if __name__ == "__main__":
    sys.exit(main())
