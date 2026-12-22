"""OpenTelemetry traces exported to the RHOAI MLflow OTLP endpoint (/v1/traces).

Span tree visible in MLflow "GenAI apps & agents":
    <agent>/<profile> | <message>   (AGENT, root)
    ├── guardrails                  (GUARDRAIL)
    ├── tool:<name>                 (TOOL, one per MCP call)
    └── llm-response                (CHAT_MODEL, token usage)
"""
import json
import logging
import threading
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

import httpx

from . import mlflow_auth
from .config import AgentSettings

logger = logging.getLogger(__name__)

_tracer = None
# After a cluster restart MLflow may answer after the agent starts: the setup is tried again in the
# background (these waits, then every 5 min) instead of leaving the agent untraced for its whole life
RETRY_SECONDS = (10, 20, 30, 60, 120, 300)


def _experiment_id(settings: AgentSettings, retries: int = 5) -> str:
    base = settings.mlflow_tracking_uri.rstrip("/")
    headers = mlflow_auth.headers(settings)
    verify = mlflow_auth.ca_bundle() or False
    name = settings.mlflow_experiment_name or f"agent-{settings.agent_id}"
    for attempt in range(1, retries + 1):
        try:
            r = httpx.get(f"{base}/api/2.0/mlflow/experiments/get-by-name",
                          params={"experiment_name": name}, headers=headers, verify=verify, timeout=10)
            if r.status_code == 200:
                return r.json()["experiment"]["experiment_id"]
            r = httpx.post(f"{base}/api/2.0/mlflow/experiments/create", json={"name": name},
                           headers=headers, verify=verify, timeout=10)
            if r.status_code == 200:
                return r.json()["experiment_id"]
            logger.warning("MLflow experiment '%s': HTTP %s %s", name, r.status_code, r.text[:200])
        except Exception as e:
            logger.warning("MLflow experiment resolution %d/%d: %s", attempt, retries, e)
        if attempt < retries:
            time.sleep(3)
    return ""


def init(settings: AgentSettings) -> None:
    if not settings.mlflow_tracking_uri:
        logger.info("Tracing disabled (MLFLOW_TRACKING_URI not set)")
        return
    if not _setup(settings, retries=2):
        threading.Thread(target=_setup_later, args=(settings,), name="mlflow-tracing-setup", daemon=True).start()


def _setup_later(settings: AgentSettings) -> None:
    attempt = 0
    while not _setup(settings, retries=1):
        time.sleep(RETRY_SECONDS[min(attempt, len(RETRY_SECONDS) - 1)])
        attempt += 1


def _setup(settings: AgentSettings, retries: int) -> bool:
    """True once tracing is on, or when it cannot be (no OpenTelemetry): nothing left to retry."""
    global _tracer
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        experiment_id = _experiment_id(settings, retries=retries)
        if not experiment_id:
            logger.warning("MLflow experiment unavailable — tracing off until it answers")
            return False
        headers = mlflow_auth.headers(settings)
        headers["x-mlflow-experiment-id"] = experiment_id
        # The OTLP receiver is under the tracking URI's prefix (/mlflow on OpenShift AI 3.6;
        # it was at the server root in 3.5)
        uri = urlsplit(settings.mlflow_tracking_uri)
        exporter = OTLPSpanExporter(
            endpoint=f"{uri.scheme}://{uri.netloc}{uri.path.rstrip('/')}/v1/traces",
            headers=headers,
            certificate_file=mlflow_auth.ca_bundle(),
            timeout=30,
        )
        provider = TracerProvider(resource=Resource.create({"service.name": f"{settings.agent_id}-agent"}))
        provider.add_span_processor(BatchSpanProcessor(exporter))
        # Private provider: only our explicit spans go to MLflow. As the global provider it
        # also exported library HTTP spans (probes, agent-card fetches), which flooded
        # the experiment with traces without inputs/outputs.
        _tracer = provider.get_tracer(f"{settings.agent_id}-agent")
        logger.info("Tracing enabled → MLflow experiment %s", experiment_id)
        return True
    except ImportError as e:
        logger.warning("OpenTelemetry packages not installed: %s", e)
        return True
    except Exception as e:
        logger.warning("Tracing init failed: %s", e, exc_info=True)
        return False


def _j(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def log_agent_trace(
    agent_id: str,
    profile: str,
    model: str,
    input_text: str,
    output_text: str,
    tool_calls: List[Dict[str, Any]],
    usage: Optional[Dict[str, Any]],
    response_id: Optional[str],
    duration_ms: int,
    metadata: Optional[Dict[str, Any]] = None,
    traceparent: Optional[str] = None,
    steps: Optional[List[Dict[str, Any]]] = None,
) -> None:
    """Spans of one agent run. With the caller's W3C traceparent (A2A metadata) they join the
    caller's trace (backend chat turn or processing) as children of its A2A span; without it
    the run is a trace of its own. `steps` (an agent that runs its own loop, e.g. LangGraph): its
    model calls and tool calls in order, each {"type": "model"|"tool", ..., "end_ns"}, one span each,
    instead of the tool spans and the single model span built from tool_calls and usage."""
    if _tracer is None:
        return
    try:
        from opentelemetry.trace import StatusCode
        from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

        meta = metadata or {}
        prompt = meta.get("prompt") or {}
        parent = TraceContextTextMapPropagator().extract({"traceparent": traceparent}) if traceparent else None
        start_ns = time.time_ns() - int(duration_ms) * 1_000_000
        name = f"{agent_id}/{profile} | {input_text[:80].replace(chr(10), ' ').strip()}"
        with _tracer.start_as_current_span(name, context=parent, start_time=start_ns, attributes={
            "mlflow.traceName": name,
            "mlflow.spanType": "AGENT",
            "session.id": str(meta.get("context_id") or ""),
            "agent.id": agent_id,
            "agent.profile": profile,
            "a2a.task_id": str(meta.get("task_id") or ""),
            "prompt.name": str(prompt.get("name") or ""),
            "prompt.version": str(prompt.get("version") or ""),
            "prompt.source": str(prompt.get("source") or ""),
            "response.id": response_id or "",
            "duration_ms": duration_ms,
        }) as root:
            root.set_attribute("mlflow.spanInputs", _j({"message": input_text[:4000], "profile": profile}))

            if meta.get("guardrails"):
                with _tracer.start_as_current_span("guardrails", attributes={"mlflow.spanType": "GUARDRAIL"}) as g:
                    g.set_attribute("mlflow.spanOutputs", _j(meta["guardrails"]))

            if steps:
                _step_spans(steps, start_ns)
            for i, tc in enumerate([] if steps else tool_calls):
                tool = tc.get("name") or f"tool-{i}"
                with _tracer.start_as_current_span(f"tool:{tool}", attributes={
                    "mlflow.spanType": "TOOL", "tool.name": tool, "tool.server": str(tc.get("server") or ""),
                }) as span:
                    span.set_attribute("mlflow.spanInputs", _j({"arguments": tc.get("arguments", "")}))
                    span.set_attribute("mlflow.spanOutputs", _j({"output": str(tc.get("output") or "")[:4000],
                                                                 "error": tc.get("error")}))
                    if tc.get("error"):
                        span.set_status(StatusCode.ERROR, str(tc["error"]))

            with _tracer.start_as_current_span("llm-response" if not steps else "answer", attributes={
                "mlflow.spanType": "CHAT_MODEL" if not steps else "CHAIN",
                "gen_ai.request.model": model, "gen_ai.response.model": model,
            }) as llm:
                u = usage or {}
                inp, out = int(u.get("input_tokens", 0) or 0), int(u.get("output_tokens", 0) or 0)
                llm.set_attribute("gen_ai.usage.input_tokens", inp)
                llm.set_attribute("gen_ai.usage.output_tokens", out)
                llm.set_attribute("mlflow.spanOutputs", _j({
                    "choices": [{"message": {"role": "assistant", "content": output_text[:4000]}}],
                    "usage": {"prompt_tokens": inp, "completion_tokens": out, "total_tokens": inp + out},
                }))

            root.set_attribute("mlflow.spanOutputs", _j({
                "response": output_text[:4000],
                "decision": meta.get("decision") or None,
                "tools_used": [tc.get("name") for tc in tool_calls],
                "prompt": prompt,
            }))
    except Exception as e:
        logger.warning("Tracing error: %s", e)


def _step_spans(steps: List[Dict[str, Any]], start_ns: int) -> None:
    """One span per model call (CHAT_MODEL: model, tokens, the tools it asked for) and per tool call
    (TOOL: arguments, output), each from the end of the previous step to its own end."""
    from opentelemetry.trace import StatusCode

    previous = start_ns
    for i, step in enumerate(steps):
        end = int(step.get("end_ns") or previous)
        if step.get("type") == "model":
            u = step.get("usage") or {}
            inp, out = int(u.get("input_tokens", 0) or 0), int(u.get("output_tokens", 0) or 0)
            span = _tracer.start_span(f"model:{step.get('model')}", start_time=previous, attributes={
                "mlflow.spanType": "CHAT_MODEL", "gen_ai.request.model": str(step.get("model") or ""),
                "gen_ai.response.model": str(step.get("model") or ""),
                "gen_ai.usage.input_tokens": inp, "gen_ai.usage.output_tokens": out, "step": i + 1})
            span.set_attribute("mlflow.spanOutputs", _j({
                "choices": [{"message": {"role": "assistant", "content": str(step.get("text") or "")[:4000],
                                         "tool_calls": step.get("tool_calls") or []}}],
                "usage": {"prompt_tokens": inp, "completion_tokens": out, "total_tokens": inp + out}}))
        else:
            tool = step.get("name") or f"tool-{i}"
            span = _tracer.start_span(f"tool:{tool}", start_time=previous, attributes={
                "mlflow.spanType": "TOOL", "tool.name": tool, "tool.server": str(step.get("server") or ""), "step": i + 1})
            span.set_attribute("mlflow.spanInputs", _j({"arguments": step.get("arguments") or {}}))
            span.set_attribute("mlflow.spanOutputs", _j({"output": str(step.get("output") or "")[:4000],
                                                         "error": step.get("error")}))
            if step.get("error"):
                span.set_status(StatusCode.ERROR, str(step["error"])[:300])
        span.end(end_time=max(end, previous))
        previous = max(end, previous)
