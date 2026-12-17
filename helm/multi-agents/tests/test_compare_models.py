"""Tests of files/evalhub/compare_models.py against a fake EvalHub REST API (same container command
as test_registry_sync.py)."""
import importlib.util
from pathlib import Path

CHART = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("compare_models", CHART / "files/evalhub/compare_models.py")
cm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cm)

BASE = "https://evalhub.example.com"
JOBS = [{"name": f"maas-{m}-gsm8k",
         "model": {"url": "https://maas.example.com/v1", "name": m, "auth": {"secret_ref": "maas-api-key"}},
         "benchmarks": [{"provider_id": "lighteval", "id": "gsm8k", "parameters": {"num_examples": 10}}],
         "experiment": {"name": "maas-model-comparison"}} for m in ("llama-scout-17b", "gpt-oss-120b")]


class FakeEvalHub:
    """Jobs move pending -> running -> <final> at each GET."""

    def __init__(self, final=("completed", "completed")):
        self.final = list(final)
        self.jobs = {}
        self.requests = []

    def __call__(self, method, url, body=None):
        self.requests.append((method, url, body))
        if url == f"{BASE}/api/v1/health":
            return {"status": "healthy"}
        if method == "POST" and url == f"{BASE}/api/v1/evaluations/jobs":
            jid = f"job-{len(self.jobs) + 1}"
            self.jobs[jid] = {"steps": ["running", self.final[len(self.jobs)]], "body": body}
            return {"resource": {"id": jid}, "status": {"state": "pending"}}
        jid = url.rsplit("/", 1)[1]
        job = self.jobs[jid]
        state = job["steps"].pop(0) if len(job["steps"]) > 1 else job["steps"][0]
        results = {"benchmarks": [{"id": "gsm8k", "metrics": {"gsm8k.extractive_match": 0.7}}],
                   "mlflow_experiment_url": "https://mlflow.example.com/#/experiments/7"} if state == "completed" else None
        return {"resource": {"id": jid}, "status": {"state": state}, "results": results}


def no_sleep(_):
    pass


def test_job_requests_are_unique_per_run():
    named = cm.job_requests(JOBS, "20261217-1200")
    assert [j["name"] for j in named] == ["maas-llama-scout-17b-gsm8k-20261217-1200",
                                          "maas-gpt-oss-120b-gsm8k-20261217-1200"]
    assert JOBS[0]["name"] == "maas-llama-scout-17b-gsm8k"      # the chart's list is not changed


def test_run_submits_one_job_per_model_and_waits():
    hub = FakeEvalHub()
    assert cm.run(hub, BASE, cm.job_requests(JOBS, "r1"), timeout=60, poll=1, sleep=no_sleep) == 0
    posted = [body for method, _, body in hub.requests if method == "POST"]
    assert [b["model"]["name"] for b in posted] == ["llama-scout-17b", "gpt-oss-120b"]
    assert all(b["experiment"] == {"name": "maas-model-comparison"} for b in posted)


def test_run_fails_when_a_job_fails():
    assert cm.run(FakeEvalHub(final=("completed", "failed")), BASE, JOBS, timeout=60, poll=1, sleep=no_sleep) == 1


def test_run_times_out():
    class Stuck(FakeEvalHub):
        def __call__(self, method, url, body=None):
            result = super().__call__(method, url, body)
            if method == "GET" and "/jobs/" in url:
                result["status"]["state"] = "running"
            return result

    ticks = iter(range(0, 10000, 100))
    assert cm.run(Stuck(), BASE, JOBS, timeout=250, poll=1, sleep=no_sleep, clock=lambda: next(ticks)) == 1


def test_response_shapes():
    assert cm.job_id({"resource": {"id": "a"}}) == "a"
    assert cm.job_id({"id": "b"}) == "b"
    assert cm.job_state({"status": {"state": "Completed"}}) == "completed"
    assert cm.job_state({"state": "running"}) == "running"
    line = cm.summary({"status": {"state": "completed"}, "results": {
        "benchmarks": [{"id": "gsm8k", "score": 0.6}], "mlflow_experiment_url": "https://m/#/experiments/1"}})
    assert line == "completed | gsm8k: 0.6 | MLflow: https://m/#/experiments/1"


def test_route_lookup():
    def kube(method, url, body=None):
        assert url.endswith("/apis/route.openshift.io/v1/namespaces/demo/routes/evalhub")
        return {"spec": {"host": "evalhub-demo.apps.example.com"}}

    assert cm.evalhub_url(kube, "demo", "evalhub") == "https://evalhub-demo.apps.example.com"
