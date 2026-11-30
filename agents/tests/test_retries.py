"""The retries of a whole answer (shared/executor.py): OGX fails now and then on the model's tool calls."""
from types import SimpleNamespace

import pytest

from shared.executor import ANSWER_ATTEMPTS, DomainAgentExecutor, Profile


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
