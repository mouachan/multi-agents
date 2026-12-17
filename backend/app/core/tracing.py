"""MLflow tracing (OpenTelemetry): spans sent over OTLP/HTTP to the MLflow server of OpenShift AI.

Authentication with the pod's ServiceAccount token, TLS with the OpenShift service CA; active only
when MLFLOW_TRACKING_URI is set. The backend opens the root span of each chat turn or processing
(app/services/turn_trace.py); the agents' spans join the same trace (W3C traceparent in the A2A
request), so one turn is one MLflow trace in experiment MLFLOW_EXPERIMENT_NAME.
"""
import json
import logging
import os
import threading
from urllib.parse import quote, urlsplit
import time
from typing import Dict, List, Optional

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

_enabled = False
_tracer = None
_provider = None
_experiment_id: Optional[str] = None

# After a cluster restart MLflow may answer after the backend starts: the setup is tried again in the
# background (these waits, then every 5 min) instead of leaving the pod untraced for its whole life
RETRY_SECONDS = (10, 20, 30, 60, 120, 300)

SA_TOKEN_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/token"
SERVICE_CA_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/service-ca.crt"


def mlflow_verify():
    """TLS verification for the MLflow API: the OpenShift service CA in the cluster."""
    return SERVICE_CA_PATH if os.path.exists(SERVICE_CA_PATH) else False


def mlflow_headers() -> Dict[str, str]:
    """Authentication to the MLflow API: the pod's ServiceAccount token, and the RHOAI workspace."""
    headers: Dict[str, str] = {}
    if os.path.exists(SA_TOKEN_PATH):
        with open(SA_TOKEN_PATH) as f:
            headers["Authorization"] = f"Bearer {f.read().strip()}"
    if settings.mlflow_rhoai_workspace:
        headers["X-Mlflow-Workspace"] = settings.mlflow_rhoai_workspace
    return headers


def _resolve_experiment_id(retries: int = 5, delay: float = 3.0) -> str:
    """Resolve MLflow experiment ID from name via REST API, with retries."""
    verify = mlflow_verify()
    url = (
        f"{settings.mlflow_tracking_uri.rstrip('/')}"
        f"/api/2.0/mlflow/experiments/get-by-name"
        f"?experiment_name={settings.mlflow_experiment_name}"
    )
    headers = mlflow_headers()

    for attempt in range(1, retries + 1):
        try:
            resp = httpx.get(url, headers=headers, verify=verify, timeout=10)
            if resp.status_code == 200:
                eid = resp.json()["experiment"]["experiment_id"]
                logger.info(f"Resolved experiment '{settings.mlflow_experiment_name}' → ID {eid}")
                return eid
            if resp.status_code == 404:
                logger.warning(f"Experiment '{settings.mlflow_experiment_name}' not found, creating it")
                return _create_experiment(headers, verify)
        except Exception as e:
            logger.warning(f"Experiment resolution attempt {attempt}/{retries}: {e}")
        if attempt < retries:
            time.sleep(delay)

    logger.warning("MLflow experiment not resolved yet — tracing off until it answers")
    return ""


def _create_experiment(headers: Dict[str, str], verify) -> str:
    """Create the MLflow experiment if it doesn't exist."""
    url = f"{settings.mlflow_tracking_uri.rstrip('/')}/api/2.0/mlflow/experiments/create"
    try:
        resp = httpx.post(
            url, headers={**headers, "Content-Type": "application/json"},
            json={"name": settings.mlflow_experiment_name},
            verify=verify, timeout=10,
        )
        if resp.status_code == 200:
            eid = resp.json()["experiment_id"]
            logger.info(f"Created experiment '{settings.mlflow_experiment_name}' → ID {eid}")
            return eid
    except Exception as e:
        logger.warning(f"Could not create experiment: {e}")
    return ""


def init_mlflow():
    """Initialize OpenTelemetry tracing with OTLP exporter → MLflow (in the background if MLflow is not up)."""
    if not settings.mlflow_tracking_uri:
        logger.info("Tracing disabled (MLFLOW_TRACKING_URI not set)")
        return
    if not _setup(retries=2):
        threading.Thread(target=_setup_later, name="mlflow-tracing-setup", daemon=True).start()


def _setup_later() -> None:
    attempt = 0
    while not _setup(retries=1):
        time.sleep(RETRY_SECONDS[min(attempt, len(RETRY_SECONDS) - 1)])
        attempt += 1


def _setup(retries: int) -> bool:
    """True once tracing is on, or when it cannot be (no OpenTelemetry): nothing left to retry."""
    global _enabled, _tracer, _provider, _experiment_id
    try:
        from opentelemetry import trace
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )

        experiment_id = _resolve_experiment_id(retries=retries)
        if not experiment_id:
            return False
        _experiment_id = experiment_id

        # The OTLP receiver is under the tracking URI's prefix (/mlflow on OpenShift AI 3.6;
        # it was at the server root in 3.5)
        uri = urlsplit(settings.mlflow_tracking_uri)
        endpoint = f"{uri.scheme}://{uri.netloc}{uri.path.rstrip('/')}/v1/traces"

        otlp_headers = mlflow_headers()
        otlp_headers["x-mlflow-experiment-id"] = experiment_id

        cert_file = SERVICE_CA_PATH if os.path.exists(SERVICE_CA_PATH) else None

        exporter = OTLPSpanExporter(
            endpoint=endpoint,
            headers=otlp_headers,
            certificate_file=cert_file,
            timeout=30,
        )

        resource = Resource.create({"service.name": "multi-agent-orchestrator"})
        _provider = TracerProvider(resource=resource)
        _provider.add_span_processor(BatchSpanProcessor(exporter))
        # Private provider: only our explicit spans go to MLflow (a global provider would
        # also export library HTTP spans without inputs/outputs)

        _tracer = _provider.get_tracer("multi-agent-orchestrator")
        _enabled = True
        logger.info(
            f"OTel tracing enabled → {endpoint} (experiment={experiment_id})"
        )
        return True
    except ImportError as e:
        logger.warning(f"OpenTelemetry packages not installed: {e}")
        return True
    except Exception as e:
        logger.warning(f"Failed to initialize tracing: {e}", exc_info=True)
        return False


def shutdown_tracing():
    """Flush pending spans and shut down the TracerProvider."""
    global _provider
    if _provider:
        try:
            _provider.force_flush(timeout_millis=5000)
            _provider.shutdown()
            logger.info("OTel TracerProvider shut down, pending spans flushed")
        except Exception as e:
            logger.warning(f"Error shutting down tracing: {e}")


def is_enabled() -> bool:
    return _enabled


def _attributes(values: Dict) -> Dict:
    """OTel attribute values are primitives: drop None, serialize the rest as JSON."""
    out = {}
    for key, value in values.items():
        if value is None:
            continue
        out[key] = value if isinstance(value, (str, bool, int, float)) else json.dumps(value, ensure_ascii=False, default=str)
    return out


def start_span(name: str, parent=None, attributes: Optional[Dict] = None, start_ns: Optional[int] = None):
    """Start a span, child of parent when given; None when tracing is disabled."""
    if not _enabled:
        return None
    from opentelemetry import trace
    context = trace.set_span_in_context(parent) if parent is not None else None
    return _tracer.start_span(name, context=context, attributes=_attributes(attributes or {}), start_time=start_ns)


def set_attributes(span, attributes: Dict) -> None:
    if span is not None:
        span.set_attributes(_attributes(attributes))


def add_event(span, name: str, attributes: Optional[Dict] = None, at_ns: Optional[int] = None) -> None:
    if span is not None:
        span.add_event(name, attributes=_attributes(attributes or {}), timestamp=at_ns)


def end_span(span, error: Optional[str] = None, end_ns: Optional[int] = None) -> None:
    if span is None:
        return
    if error:
        from opentelemetry.trace import Status, StatusCode
        span.set_status(Status(StatusCode.ERROR, error[:500]))
    span.end(end_time=end_ns)


def traceparent(span) -> Optional[str]:
    """W3C traceparent of a span: sent to an agent so that its spans join the trace."""
    if span is None:
        return None
    from opentelemetry import trace
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
    carrier: Dict[str, str] = {}
    TraceContextTextMapPropagator().inject(carrier, context=trace.set_span_in_context(span))
    return carrier.get("traceparent")


def mlflow_ui_link(route: str) -> Optional[str]:
    """Link to a page of the MLflow UI (route: what follows "#", e.g. /experiments/3/runs/<id>).

    The UI of OpenShift AI reads the workspace in the query string of the page, before the "#":
    without it the UI opens the default workspace, where the experiment does not exist (MLflow home).
    """
    if not settings.mlflow_ui_url:
        return None
    workspace = f"?workspace={quote(settings.mlflow_rhoai_workspace)}" if settings.mlflow_rhoai_workspace else ""
    return f"{settings.mlflow_ui_url.rstrip('/')}/{workspace}#{route}"


def trace_link(trace_id: Optional[str]) -> Optional[str]:
    """Link to a trace: the traces of the experiment, with this one open (whatever its date)."""
    if not trace_id or not _experiment_id:
        return None
    return mlflow_ui_link(f"/experiments/{_experiment_id}/traces"
                          f"?selectedEvaluationId={quote(trace_id)}&startTimeLabel=ALL")


def mlflow_trace_id(span) -> Optional[str]:
    """MLflow id of the trace of a span ("tr-" + the OTel trace id in hex)."""
    if span is None:
        return None
    return "tr-" + format(span.get_span_context().trace_id, "032x")


def experiment_id() -> Optional[str]:
    return _experiment_id


async def log_feedback(trace_id: str, name: str, value, source: str, rationale: Optional[str] = None) -> bool:
    """A human assessment on a trace (MLflow 3 assessments): the reviewer's decision on a processing.

    It appears on the trace in the MLflow UI and in the experiment's evaluation views. A failure is only
    logged: the decision is already saved.
    """
    if not settings.mlflow_tracking_uri or not trace_id:
        return False
    body = {"assessment": {"assessment_name": name, "trace_id": trace_id, "feedback": {"value": value},
                           "source": {"source_type": "HUMAN", "source_id": source}}}
    if rationale:
        body["assessment"]["rationale"] = rationale
    url = f"{settings.mlflow_tracking_uri.rstrip('/')}/api/3.0/mlflow/traces/{trace_id}/assessments"
    try:
        async with httpx.AsyncClient(timeout=10, verify=mlflow_verify()) as client:
            response = await client.post(url, json=body, headers=mlflow_headers())
        response.raise_for_status()
        return True
    except Exception as e:
        logger.warning("Feedback %s on trace %s not logged: %s", name, trace_id, e)
        return False
