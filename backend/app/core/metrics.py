"""Prometheus metrics of the agent calls, the same whatever the agent's framework: the backend is the A2A
caller of every agent (chat, processing, review), OGX-based or LangChain.

    multiagents_agent_requests_total         {agent, profile, framework, mode, status}
    multiagents_agent_duration_seconds       {agent, framework, mode}   (histogram, the whole A2A task)
    multiagents_agent_model_tokens_total     {agent, framework, model, kind=input|output}
    multiagents_agent_tool_calls_total       {agent, framework, tool, server, status}

Served on settings.metrics_port, a port the Route does not expose (Service port "metrics",
ServiceMonitor backend; the "Multi-agents" dashboard of OpenShift AI reads them).
"""
import logging
from typing import Any, Dict, Optional

from prometheus_client import Counter, Histogram, start_http_server

from app.agents import get_profile

logger = logging.getLogger(__name__)

REQUESTS = Counter("multiagents_agent_requests", "A2A tasks sent to the agents",
                   ["agent", "profile", "framework", "mode", "status"])
DURATION = Histogram("multiagents_agent_duration_seconds", "Duration of an A2A task, as the backend sees it",
                     ["agent", "framework", "mode"], buckets=(1, 2.5, 5, 10, 20, 30, 45, 60, 90, 120, 300))
TOKENS = Counter("multiagents_agent_model_tokens", "Model tokens used by the agents",
                 ["agent", "framework", "model", "kind"])
TOOL_CALLS = Counter("multiagents_agent_tool_calls", "MCP tool calls made by the agents",
                     ["agent", "framework", "tool", "server", "status"])


def start(port: int) -> None:
    if port:
        start_http_server(port)
        logger.info("Prometheus metrics on port %d", port)


def record(metadata: Optional[Dict[str, Any]], status: str, seconds: float,
           done: Optional[Dict[str, Any]] = None) -> None:
    """One finished A2A task (done: the client's "done" event, None when the call failed)."""
    try:
        meta = metadata or {}
        profile = get_profile(meta.get("profile"))
        agent = profile.domain if profile else (meta.get("profile") or "unknown")
        framework = profile.framework if profile else "unknown"
        mode = meta.get("mode") or "chat"
        REQUESTS.labels(agent, meta.get("profile") or "", framework, mode, status).inc()
        DURATION.labels(agent, framework, mode).observe(seconds)
        if not done:
            return
        model = (done.get("model") or "").split("/")[-1] or "unknown"
        usage = done.get("usage") or {}
        for kind, keys in (("input", ("input_tokens", "prompt_tokens")), ("output", ("output_tokens", "completion_tokens"))):
            count = next((usage[k] for k in keys if isinstance(usage.get(k), (int, float))), 0)
            if count:
                TOKENS.labels(agent, framework, model, kind).inc(count)
        for call in done.get("tool_calls") or []:
            if isinstance(call, dict) and call.get("name"):
                TOOL_CALLS.labels(agent, framework, call["name"], call.get("server") or "",
                                  "error" if call.get("error") else "completed").inc()
    except Exception as e:                       # metrics never break an agent call
        logger.warning("Agent metrics not recorded: %s", e)
