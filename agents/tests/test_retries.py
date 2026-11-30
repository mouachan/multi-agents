"""The retries of a whole answer (shared/executor.py): OGX fails now and then on the model's tool calls."""
from types import SimpleNamespace

import pytest

from shared.executor import ANSWER_ATTEMPTS, GUIDED_STEP_ATTEMPTS, DomainAgentExecutor, Profile
from shared.ogx_client import wrote_tool_calls_as_text


class Updater:
    def __init__(self):
        self.statuses = []

    async def update_status(self, state, message):
        self.statuses.append(message)


def executor(failures: int):
    """An executor whose OGX response fails `failures` times (malformed tool-call arguments), then answers."""
    agent = DomainAgentExecutor.__new__(DomainAgentExecutor)
    agent.settings = SimpleNamespace(ogx_process_model="", ogx_default_model="maas/llama-scout-17b")
    agent.calls = 0

    async def respond(*_, **__):
        agent.calls += 1
        if agent.calls <= failures:
            raise RuntimeError("OGX response failed: An unexpected error occurred while generating the response.")
        return {"tool_calls": [], "output": "ok", "streamed_output": "ok", "guardrails_output": {"allowed": True}}

    agent._respond = respond
    return agent


async def test_the_answer_is_retried_until_the_last_attempt():
    agent, updater = executor(failures=ANSWER_ATTEMPTS - 1), Updater()
    result = await agent._answer(updater, Profile(prompt="p", tools=[]), {"mode": "chat"}, "", "hello")
    assert result["output"] == "ok" and agent.calls == ANSWER_ATTEMPTS
    assert len(updater.statuses) == ANSWER_ATTEMPTS - 1       # one "fallback" event per retry


async def test_the_error_is_raised_after_the_last_attempt():
    agent = executor(failures=ANSWER_ATTEMPTS)
    with pytest.raises(RuntimeError):
        await agent._answer(Updater(), Profile(prompt="p", tools=[]), {"mode": "chat"}, "", "hello")
    assert agent.calls == ANSWER_ATTEMPTS


def guided_executor(answers):
    """An executor whose OGX responses are `answers` in order: the tools called, or a text."""
    agent = DomainAgentExecutor.__new__(DomainAgentExecutor)
    agent.settings = SimpleNamespace(ogx_process_model="", ogx_default_model="maas/llama-scout-17b")
    agent.requests = []

    async def respond(updater, model, instructions, message, tools, previous, **_):
        agent.requests.append(message)
        called, text = answers.pop(0)
        calls = [{"name": name, "output": "{}", "error": None} for name in called]
        return {"tool_calls": calls, "output": text, "streamed_output": text, "response_id": f"r{len(agent.requests)}",
                "guardrails_output": {"allowed": True}, "usage": {}}

    agent._respond = respond
    return agent


PROCESS = {"mode": "process", "decision_values": ["approve", "deny", "manual_review"],
           "review_decision": "manual_review", "human_decisions": ["approve", "deny"]}
DECISION = '```json\n{"recommendation": "manual_review", "confidence": 0.5}\n```'


async def test_a_step_without_its_tool_call_is_retried_then_recorded_as_failed():
    # OGX answered without calling ocr_document twice (tools not listed, or the call written as text)
    agent = guided_executor([([], '[ocr_document(path="x")]'), ([], ""), (["get_claim"], ""), ([], DECISION)])
    profile = Profile(prompt="p", tools=["ocr_document", "get_claim"])
    result = await agent._answer(Updater(), profile, PROCESS, "", "Process the claim")
    failed = [c for c in result["tool_calls"] if c["name"] == "ocr_document"]
    assert len(failed) == 1 and "after 2 attempts" in failed[0]["error"]
    assert len(agent.requests) == GUIDED_STEP_ATTEMPTS + 2
    assert "these workflow steps failed" in agent.requests[-1].lower() and "ocr_document" in agent.requests[-1]


async def test_a_step_called_on_the_second_attempt_succeeds():
    agent = guided_executor([([], "no call"), (["ocr_document"], ""), ([], DECISION)])
    result = await agent._answer(Updater(), Profile(prompt="p", tools=["ocr_document"]), PROCESS, "", "Process")
    assert [c for c in result["tool_calls"] if c.get("error")] == []
    assert "All workflow tools have returned" in agent.requests[-1]


async def test_a_retried_final_answer_asks_for_the_decision_again():
    agent = guided_executor([(["ocr_document"], ""), ([], "[ocr_document(path='x')]"), ([], DECISION)])
    await agent._answer(Updater(), Profile(prompt="p", tools=["ocr_document"]), PROCESS, "", "Process")
    assert "tool calls as text" in agent.requests[-1] and '"recommendation"' in agent.requests[-1]


def test_tool_calls_written_as_text_are_recognised():
    for text in ['[ get_tender(tender_id="AO-1") ]', '[\n get_tender(x=1),\n get_tender_documents(x=1)\n]',
                 '\\[get_tender(x=1)\\]', '[functions.get_claim(x=1)]', '{"name": "get_claim", "parameters": {}}']:
        assert wrote_tool_calls_as_text(text), text
    for text in ["Voir [document(s)] joints", "computed with compute_payout.", "[the claim](link)"]:
        assert not wrote_tool_calls_as_text(text), text
