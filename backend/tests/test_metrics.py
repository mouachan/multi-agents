"""Agent metrics (app/core/metrics.py): every A2A task counted the same way, whatever the agent's framework."""
from prometheus_client import REGISTRY

from app.core import metrics


def value(name, **labels):
    return REGISTRY.get_sample_value(name, labels) or 0


def test_a_task_is_counted_with_its_framework_tokens_and_tools():
    before = value("multiagents_agent_requests_total", agent="science", profile="science", framework="LangGraph",
                   mode="chat", status="completed")
    done = {"status": "completed", "model": "glm-53-flash", "usage": {"input_tokens": 1000, "output_tokens": 120},
            "tool_calls": [{"name": "compute_reaction_barrier", "server": "science-server"},
                           {"name": "propose_lesson", "server": "memory-server", "error": "denied"}]}
    metrics.record({"profile": "science", "mode": "chat"}, "completed", 12.5, done)
    assert value("multiagents_agent_requests_total", agent="science", profile="science", framework="LangGraph",
                 mode="chat", status="completed") == before + 1
    assert value("multiagents_agent_model_tokens_total", agent="science", framework="LangGraph", model="glm-53-flash",
                 kind="input") >= 1000
    assert value("multiagents_agent_tool_calls_total", agent="science", framework="LangGraph", tool="propose_lesson",
                 server="memory-server", status="error") >= 1


def test_the_ogx_agents_and_failures_are_counted_too():
    metrics.record({"profile": "courrier_info", "mode": "chat"}, "error", 0.4)
    assert value("multiagents_agent_requests_total", agent="postal", profile="courrier_info", framework="OGX",
                 mode="chat", status="error") >= 1
    metrics.record({"profile": "claims", "mode": "process"}, "completed", 30,
                   {"model": "maas/llama-scout-17b", "usage": {"prompt_tokens": 50, "completion_tokens": 5}})
    assert value("multiagents_agent_model_tokens_total", agent="claims", framework="OGX", model="llama-scout-17b",
                 kind="output") >= 5
