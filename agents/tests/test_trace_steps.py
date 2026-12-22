"""The trace of an agent that runs its own loop (shared/tracing.py, steps): one span per model call and
per tool call, in order, with the model, the tokens, the arguments and the outputs."""
import json

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from shared import tracing


def test_each_model_call_and_tool_call_is_a_span(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(tracing, "_tracer", provider.get_tracer("test"))
    t = 1_000_000_000_000
    steps = [
        {"type": "tool", "name": "search_lessons", "server": "memory-server", "arguments": {"query": "barrier"},
         "output": "[]", "end_ns": t + 1},
        {"type": "model", "model": "glm-53-flash", "usage": {"input_tokens": 900, "output_tokens": 40}, "text": "",
         "tool_calls": [{"name": "compute_reaction_barrier", "arguments": {"method": "neb"}}], "end_ns": t + 2},
        {"type": "tool", "name": "compute_reaction_barrier", "server": "science-server", "arguments": {"method": "neb"},
         "output": '{"converged": false}', "end_ns": t + 3},
        {"type": "model", "model": "glm-53-flash", "usage": {"input_tokens": 1000, "output_tokens": 120},
         "text": "NEB did not converge.", "tool_calls": [], "end_ns": t + 4},
    ]
    tracing.log_agent_trace("science", "science", "glm-53-flash", "Barrière HCN ?", "NEB did not converge.",
                            [{"name": "compute_reaction_barrier"}], {"input_tokens": 1900, "output_tokens": 160},
                            None, 10, steps=steps)
    spans = sorted(exporter.get_finished_spans(), key=lambda s: (s.start_time, s.attributes.get("step", 0)))
    names = [s.name for s in spans if s.attributes.get("step")]
    assert names == ["tool:search_lessons", "model:glm-53-flash", "tool:compute_reaction_barrier", "model:glm-53-flash"]
    model = next(s for s in spans if s.name == "model:glm-53-flash")
    assert model.attributes["gen_ai.request.model"] == "glm-53-flash" and model.attributes["gen_ai.usage.input_tokens"] == 900
    tool = next(s for s in spans if s.name == "tool:compute_reaction_barrier")
    assert json.loads(tool.attributes["mlflow.spanInputs"]) == {"arguments": {"method": "neb"}}
    assert "converged" in tool.attributes["mlflow.spanOutputs"]
    assert not [s for s in spans if s.name == "llm-response"]       # the steps replace the single model span
