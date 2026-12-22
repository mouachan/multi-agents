"""The LangChain executor of the science agent: a scripted model and stub MCP tools, the real LangGraph
agent and an in-memory session store. Run in the science-agent image:
    podman run --rm <image> python -m pytest -q -p no:cacheprovider test_langchain_executor.py
"""
import json
from types import SimpleNamespace
from typing import Any, List

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

import langchain_executor
from langchain_executor import LESSONS_TOOL, LangChainExecutor

NEB = {"barrier_kcal_mol": 110.2, "converged": False, "steps": 100, "warning": "NOT CONVERGED"}
SCAN = {"barrier_kcal_mol": 46.65, "converged": True, "published": {"barrier_kcal_mol": [44.5, 48.2]}}
LESSON = {"id": "0b5c", "title": "HCN->HNC barrier: use scan, not NEB", "lesson": "Use scan.", "evidence": "neb 100 steps",
          "status": "proposed"}


class ScriptedModel(BaseChatModel):
    """Answers with the given messages in order; records what it was sent."""
    replies: List[AIMessage]
    sent: List[Any] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.sent.append(messages)
        return ChatResult(generations=[ChatGeneration(message=self.replies.pop(0))])


def call(name: str, i: int, **args) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call-{i}"}])


def stub_tools(calls: list):
    async def compute_reaction_barrier(reaction: str, method: str) -> str:
        """Barrier."""
        calls.append(("compute_reaction_barrier", method))
        return json.dumps(SCAN if method == "scan" else NEB)

    async def propose_lesson(title: str, lesson: str, evidence: str) -> str:
        """Lesson."""
        calls.append(("propose_lesson", title))
        return json.dumps({"success": True, "lesson": LESSON})

    return [StructuredTool.from_function(coroutine=f, name=f.__name__) for f in (compute_reaction_barrier, propose_lesson)]


class Updater:
    def __init__(self):
        self.statuses, self.artifacts = [], []

    async def update_status(self, state, message):
        self.statuses.append(json.loads(json.dumps(dict(message.metadata))) if message.HasField("metadata") else {})

    async def add_artifact(self, parts, **kwargs):
        self.artifacts.append(parts[0].text)


@pytest.fixture
def executor(monkeypatch):
    agent = LangChainExecutor.__new__(LangChainExecutor)
    agent.settings = SimpleNamespace(ogx_max_tokens=512, guardrails_buffer_output=False)
    agent.guardrails = SimpleNamespace(enabled=False)
    saver = InMemorySaver()

    async def checkpointer():
        return saver
    agent.checkpointer = checkpointer
    return agent


async def test_a_failed_method_is_corrected_and_a_lesson_proposed(executor, monkeypatch):
    model = ScriptedModel(replies=[
        call("compute_reaction_barrier", 1, reaction="HCN->HNC", method="neb"),
        call("compute_reaction_barrier", 2, reaction="HCN->HNC", method="scan"),
        call("propose_lesson", 3, title=LESSON["title"], lesson="Use scan.", evidence="neb 100 steps"),
        AIMessage(content="NEB did not converge. With scan: 46.65 kcal/mol, within 44.5-48.2."),
    ])
    monkeypatch.setattr(executor, "_model", lambda key: model)
    calls, updater = [], Updater()
    result = await executor._answer(updater, "instructions", "Calcule la barrière avec NEB", stub_tools(calls),
                                    "user-key", "session-1")
    assert calls == [("compute_reaction_barrier", "neb"), ("compute_reaction_barrier", "scan"),
                     ("propose_lesson", LESSON["title"])]
    assert result["streamed_output"].startswith("NEB did not converge")
    assert [c["name"] for c in result["tool_calls"]] == ["compute_reaction_barrier", "compute_reaction_barrier",
                                                         "propose_lesson"]
    assert result["lessons_proposed"] == [{k: LESSON[k] for k in ("id", "title", "lesson", "evidence")}]
    events = [(s["event"], s["name"], s.get("server")) for s in updater.statuses]
    assert events[:2] == [("tool_call", "compute_reaction_barrier", "science-server"),
                          ("tool_result", "compute_reaction_barrier", "science-server")]
    assert ("tool_result", "propose_lesson", "memory-server") in events
    assert json.loads(updater.statuses[0]["arguments"]) == {"reaction": "HCN->HNC", "method": "neb"}
    assert json.loads(updater.statuses[1]["arguments"]) == {"reaction": "HCN->HNC", "method": "neb"}   # with its result


async def test_the_session_continues_from_the_store(executor, monkeypatch):
    first = ScriptedModel(replies=[AIMessage(content="The barrier is 46.65 kcal/mol (scan).")])
    monkeypatch.setattr(executor, "_model", lambda key: first)
    await executor._answer(Updater(), "instructions", "Barrière HCN->HNC ?", [], "k", "session-2")
    # a new agent (sandbox recreated) on the same session: the model gets the earlier turns
    second = ScriptedModel(replies=[AIMessage(content="We computed the HCN->HNC barrier: 46.65 kcal/mol.")])
    monkeypatch.setattr(executor, "_model", lambda key: second)
    await executor._answer(Updater(), "instructions", "Où en étions-nous ?", [], "k", "session-2")
    history = [m.content for m in second.sent[0] if isinstance(m, (HumanMessage, AIMessage))]
    assert history == ["Barrière HCN->HNC ?", "The barrier is 46.65 kcal/mol (scan).", "Où en étions-nous ?"]
    # another session starts empty
    third = ScriptedModel(replies=[AIMessage(content="Hello.")])
    monkeypatch.setattr(executor, "_model", lambda key: third)
    await executor._answer(Updater(), "instructions", "Où en étions-nous ?", [], "k", "session-3")
    assert [m.content for m in third.sent[0] if isinstance(m, HumanMessage)] == ["Où en étions-nous ?"]


def search_tool(answer):
    async def search_lessons(query: str, limit: int = 3) -> str:
        """Lessons."""
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer)
    return StructuredTool.from_function(coroutine=search_lessons, name=LESSONS_TOOL)


async def test_the_validated_lessons_are_read_by_the_code(executor):
    lesson = {"title": LESSON["title"], "lesson": "Use scan.", "status": "validated"}
    updater = Updater()
    found = await executor._validated_lessons([search_tool({"success": True, "lessons": [lesson]})], "barrière", updater)
    assert found == [lesson]
    assert updater.statuses[0]["name"] == LESSONS_TOOL and updater.statuses[0]["server"] == "memory-server"


async def test_without_memory_the_agent_answers_without_lessons(executor):
    assert await executor._validated_lessons([], "barrière", Updater()) == []
    assert await executor._validated_lessons([search_tool(RuntimeError("down"))], "barrière", Updater()) == []
    assert await executor._validated_lessons([search_tool({"success": False, "error": "denied"})], "q", Updater()) == []


def test_the_model_is_called_on_the_maas_with_the_user_key(executor, monkeypatch):
    monkeypatch.setattr(langchain_executor, "MODEL_BASE_URL", "https://maas.example/llm/v1")
    model = executor._model("user-maas-key")
    assert model.openai_api_key.get_secret_value() == "user-maas-key"
    assert model.openai_api_base == "https://maas.example/llm/v1"
    assert model.model_kwargs == {"parallel_tool_calls": False}


async def test_an_announced_tool_call_is_made(executor, monkeypatch):
    model = ScriptedModel(replies=[
        call("compute_reaction_barrier", 1, reaction="HCN->HNC", method="neb"),
        AIMessage(content="The calculation did not converge. I will now try the scan method."),
        call("compute_reaction_barrier", 2, reaction="HCN->HNC", method="scan"),
        AIMessage(content="With scan: 46.65 kcal/mol."),
        call("propose_lesson", 3, title=LESSON["title"], lesson="Use scan.", evidence="neb 100 steps"),   # the guard
        AIMessage(content="Lesson proposed."),
    ])
    monkeypatch.setattr(executor, "_model", lambda key: model)
    calls = []
    result = await executor._answer(Updater(), "instructions", "NEB please", stub_tools(calls), "k", "session-4")
    assert calls == [("compute_reaction_barrier", "neb"), ("compute_reaction_barrier", "scan"),
                     ("propose_lesson", LESSON["title"])]
    assert "did not converge" in result["streamed_output"] and "46.65" in result["streamed_output"]


async def test_an_announced_lesson_is_proposed(executor, monkeypatch):
    model = ScriptedModel(replies=[
        AIMessage(content="With scan: 46.65 kcal/mol. Je propose une leçon pour ne plus utiliser NEB ici."),
        call("propose_lesson", 1, title=LESSON["title"], lesson="Use scan.", evidence="neb 100 steps"),
        AIMessage(content="Lesson proposed: a person must validate it."),
    ])
    monkeypatch.setattr(executor, "_model", lambda key: model)
    calls = []
    result = await executor._answer(Updater(), "instructions", "NEB please", stub_tools(calls), "k", "session-6")
    assert calls == [("propose_lesson", LESSON["title"])] and len(result["lessons_proposed"]) == 1


async def test_announcements_are_continued_a_bounded_number_of_times(executor, monkeypatch):
    model = ScriptedModel(replies=[AIMessage(content="I will now try the scan method.")] * 4)
    monkeypatch.setattr(executor, "_model", lambda key: model)
    result = await executor._answer(Updater(), "instructions", "NEB please", stub_tools([]), "k", "session-5")
    assert len(model.sent) == 4 and result["streamed_output"]


def test_lessons_are_put_first_in_the_instructions():
    from langchain_executor import LESSONS_RULE
    text = LESSONS_RULE.format(lessons="- HCN->HNC barrier: use scan, not NEB: Use scan.") + "You are a chemist."
    assert text.startswith("VALIDATED LESSONS") and text.endswith("You are a chemist.")


def test_french_announcements_are_recognized():
    from langchain_executor import ANNOUNCED
    for text in ("Essayons d'abord avec la méthode neb.", "Je vais maintenant essayer avec scan.",
                 "Je propose une leçon pour éviter cette erreur.", "Let's try the scan method."):
        assert ANNOUNCED.search(text), text
    assert not ANNOUNCED.search("La barrière est de 46,65 kcal/mol (méthode scan).")


async def test_a_corrected_calculation_without_a_lesson_gets_one(executor, monkeypatch):
    model = ScriptedModel(replies=[
        call("compute_reaction_barrier", 1, reaction="HCN->HNC", method="neb"),
        call("compute_reaction_barrier", 2, reaction="HCN->HNC", method="scan"),
        AIMessage(content="NEB did not converge; scan: 46.65 kcal/mol. A lesson has been proposed."),
        call("propose_lesson", 3, title=LESSON["title"], lesson="Use scan.", evidence="neb 100 steps"),
        AIMessage(content="Lesson proposed: a person must validate it."),
    ])
    monkeypatch.setattr(executor, "_model", lambda key: model)
    calls = []
    result = await executor._answer(Updater(), "instructions", "NEB please", stub_tools(calls), "k", "session-7")
    assert [c[0] for c in calls] == ["compute_reaction_barrier", "compute_reaction_barrier", "propose_lesson"]
    assert len(result["lessons_proposed"]) == 1


async def test_a_converged_first_calculation_needs_no_lesson(executor, monkeypatch):
    model = ScriptedModel(replies=[call("compute_reaction_barrier", 1, reaction="HCN->HNC", method="scan"),
                                   AIMessage(content="Scan: 46.65 kcal/mol.")])
    monkeypatch.setattr(executor, "_model", lambda key: model)
    result = await executor._answer(Updater(), "instructions", "scan please", stub_tools([]), "k", "session-8")
    assert len(model.sent) == 2 and result["lessons_proposed"] == []


async def test_a_lesson_given_but_not_cited_is_said_under_the_answer(executor, monkeypatch):
    lesson = {"title": "HCN->HNC barrier: use scan, not NEB", "lesson": "Use scan."}
    for text, said in (("Scan: 46.65 kcal/mol.", True), ("Following HCN->HNC barrier: use scan, not NEB: 46.65.", False)):
        model = ScriptedModel(replies=[AIMessage(content=text)])
        monkeypatch.setattr(executor, "_model", lambda key: model)
        result = await executor._answer(Updater(), "instructions", "barrier?", [], "k", f"session-{said}", [lesson], "fr")
        assert ("Leçon validée prise en compte : « HCN->HNC barrier: use scan, not NEB »" in result["streamed_output"]) is said


async def test_the_text_written_with_a_tool_call_is_kept(executor, monkeypatch):
    with_call = AIMessage(content="NEB did not converge; scan: 46.65 kcal/mol.",
                          tool_calls=[{"name": "propose_lesson", "id": "call-1",
                                       "args": {"title": LESSON["title"], "lesson": "Use scan.", "evidence": "neb"}}])
    model = ScriptedModel(replies=[with_call, AIMessage(content="Lesson proposed: a person must validate it.")])
    monkeypatch.setattr(executor, "_model", lambda key: model)
    result = await executor._answer(Updater(), "instructions", "NEB please", stub_tools([]), "k", "session-9")
    assert "46.65 kcal/mol" in result["streamed_output"] and "Lesson proposed" in result["streamed_output"]


async def test_the_steps_of_the_run_are_recorded_for_the_trace(executor, monkeypatch):
    import langchain_executor
    langchain_executor._steps.set([])
    model = ScriptedModel(replies=[call("compute_reaction_barrier", 1, reaction="HCN->HNC", method="scan"),
                                   AIMessage(content="Scan: 46.65 kcal/mol.")])
    monkeypatch.setattr(executor, "_model", lambda key: model)
    await executor._answer(Updater(), "instructions", "scan please", stub_tools([]), "k", "session-10")
    steps = langchain_executor.current_steps()
    assert [s["type"] for s in steps] == ["model", "tool", "model"]
    assert steps[1]["name"] == "compute_reaction_barrier" and steps[1]["arguments"] == {"reaction": "HCN->HNC", "method": "scan"}
    assert '"converged": true' in steps[1]["output"]
