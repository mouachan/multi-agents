"""The chat (app/services/chat): conversations, routing, the streamed answer, the saved messages."""
import json

from a2a.types import Message, Part, Role, StreamResponse, TaskState, TaskStatus, TaskStatusUpdateEvent
from google.protobuf import json_format, struct_pb2

from app.services.a2a_client import A2AClient
from conftest import API

LESSON = {"id": "7f1c2b9e-1111-4c2d-9a0b-123456789abc", "title": "NEB needs convergence",
          "lesson": "Check converged before giving a barrier; use method=scan for HCN->HNC.",
          "evidence": "NEB: 13.3 kcal/mol, converged=false; scan: 45.6 kcal/mol (published 44.5-48.2)"}


async def send(client, session_id: str, message: str):
    """Send a message; returns the server-sent events of the answer."""
    response = await client.post(f"{API}/chat/sessions/{session_id}/messages", json={"message": message})
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


async def test_new_conversation_has_a_welcome_message(client):
    session = (await client.post(f"{API}/chat/sessions", json={"locale": "en"})).json()
    assert session["welcome_message"].startswith("Welcome")
    messages = (await client.get(f"{API}/chat/sessions/{session['session_id']}/messages")).json()
    assert [m["role"] for m in messages] == ["assistant"]


async def test_message_is_routed_and_the_answer_saved(client, agent):
    agent.answer.update(output="Claim CLM-2024-0011 is pending.", tool_calls=[{"name": "get_claim"}],
                        usage={"input_tokens": 10, "output_tokens": 5}, model="maas/llama-scout-17b")
    session = (await client.post(f"{API}/chat/sessions", json={"locale": "fr"})).json()

    events = await send(client, session["session_id"], "Quel est le statut du sinistre CLM-2024-0011 ?")
    types = [event["type"] for event in events]
    assert types[0] == "routing" and events[0]["agent_id"] == "claims"
    assert "agent_resolved" in types and "text_delta" in types and types[-1] == "done"
    done = events[-1]
    assert done["usage"] == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    assert done["model_id"] == "llama-scout-17b"

    sent = agent.requests[-1]["metadata"]
    assert sent["mode"] == "chat" and sent["language"] == "fr"
    messages = (await client.get(f"{API}/chat/sessions/{session['session_id']}/messages")).json()
    assert [m["role"] for m in messages] == ["assistant", "user", "assistant"]
    assert messages[-1]["content"] == "Claim CLM-2024-0011 is pending."


async def test_json_blocks_are_not_shown_to_the_reader(client, agent):
    agent.answer.update(output='Done.\n```json\n{"recommendation": "approve"}\n```')
    session = (await client.post(f"{API}/chat/sessions", json={})).json()
    events = await send(client, session["session_id"], "Traiter le sinistre CLM-2024-0011")
    assert events[-1]["type"] == "done"
    replaced = [e for e in events if e["type"] == "text_replace"]
    assert replaced and replaced[-1]["text"] == "Done."


async def test_answers_are_masked_when_the_guardrails_could_not_check(client, agent):
    agent.answer.update(output="Write to jean.dupont@example.com",
                        guardrails={"output": {"status": "error"}})
    session = (await client.post(f"{API}/chat/sessions", json={})).json()
    events = await send(client, session["session_id"], "Contact du sinistre CLM-2024-0011")
    assert [e for e in events if e["type"] == "text_replace"][-1]["text"] == "Write to [EMAIL_ADDRESS]"


async def test_conversations_are_listed_and_deleted(client, agent):
    created = (await client.post(f"{API}/chat/sessions", json={})).json()["session_id"]
    listed = {s["session_id"] for s in (await client.get(f"{API}/chat/sessions")).json()}
    assert created in listed
    await client.delete(f"{API}/chat/sessions/{created}")
    assert (await client.get(f"{API}/chat/sessions/{created}/messages")).status_code == 404


def test_a_message_naming_one_domain_stays_in_it():
    from app.services.chat.routing import named_domain
    assert named_domain("Liste les appels d'offres en revue manuelle") == "tenders"
    assert named_domain("Où est mon colis 6C123456789FR ?") == "postal"
    assert named_domain("Détail du sinistre CLM-2024-0011") == "claims"
    assert named_domain("Combien de dossiers en attente ?") is None             # no domain named
    assert named_domain("Sinistres et réclamations en attente") is None         # several domains
    assert named_domain("Quelle est la barrière de HCN vers HNC ?") == "science"
    assert named_domain("What is the activation energy of this reaction?") == "science"
    assert named_domain("Calcule le tarif d'un colis de 2 kg") == "postal"       # "calcul" is not chemistry


async def test_a_chemistry_question_goes_to_the_science_agent(client, agent):
    agent.answer.update(output="The NEB did not converge.")
    session = (await client.post(f"{API}/chat/sessions", json={"locale": "fr"})).json()
    events = await send(client, session["session_id"], "Calcule la barrière de HCN vers HNC avec la méthode NEB")
    assert events[0]["type"] == "routing" and events[0]["agent_id"] == "science"
    sent = agent.requests[-1]
    assert sent["url"] == "http://science-agent.test:8090" and sent["metadata"]["profile"] == "science"
    assert sent["context_id"] == session["session_id"]      # the LangGraph thread of the conversation

    # a follow-up without chemistry words stays with the agent of the conversation
    await send(client, session["session_id"], "Où en étions-nous ?")
    assert agent.requests[-1]["url"] == "http://science-agent.test:8090"


async def test_the_lessons_proposed_by_the_agent_come_with_the_answer(client, agent):
    agent.answer.update(output="Scan: 45.6 kcal/mol. I propose a lesson.",
                        lessons_proposed=[{**LESSON, "embedding": [0.1] * 3}])
    session = (await client.post(f"{API}/chat/sessions", json={})).json()
    events = await send(client, session["session_id"], "Calcule la barrière de HCN vers HNC")
    assert events[-1]["type"] == "done" and events[-1]["lessons"] == [LESSON]   # the contract's fields only
    saved = (await client.get(f"{API}/chat/sessions/{session['session_id']}/messages")).json()[-1]
    assert saved["saved_trace"]["done"]["lessons"] == [LESSON]                  # shown again when reloaded


async def test_other_agents_propose_no_lesson(client, agent):
    agent.answer.update(output="Claim CLM-2024-0011 is pending.")
    session = (await client.post(f"{API}/chat/sessions", json={})).json()
    events = await send(client, session["session_id"], "Statut du sinistre CLM-2024-0011")
    assert events[-1]["agent_id"] == "claims" and events[-1]["lessons"] == []


async def test_the_lessons_of_the_agents_final_message_reach_the_done_event(monkeypatch):
    """The real A2A client: the science agent puts its lessons in the metadata of its final message."""
    metadata = struct_pb2.Struct()
    json_format.ParseDict({"output": "Scan: 45.6 kcal/mol.", "lessons_proposed": [LESSON]}, metadata)
    completed = StreamResponse(status_update=TaskStatusUpdateEvent(
        task_id="task-1", context_id="session_x", status=TaskStatus(
            state=TaskState.TASK_STATE_COMPLETED,
            message=Message(message_id="m1", role=Role.ROLE_AGENT, parts=[Part(text="Scan: 45.6 kcal/mol.")],
                            metadata=metadata))))

    class ScienceAgent:
        async def send_message(self, request):
            yield completed

    a2a = A2AClient()

    async def sdk_client(base_url):
        return ScienceAgent()

    async def agent_card(base_url):
        return {}
    monkeypatch.setattr(a2a, "_client", sdk_client)
    monkeypatch.setattr(a2a, "agent_card", agent_card)

    events = [event async for event in a2a.stream("http://science-agent.test:8090", "x", context_id="session_x")]
    assert events[-1]["type"] == "done" and events[-1]["lessons_proposed"] == [LESSON]


def test_a_restarting_agent_is_said_so_not_the_raw_http_error():
    from types import SimpleNamespace
    from app.services.chat.turn import agent_error_message
    profile = SimpleNamespace(name="Science Agent", name_fr="Agent Science")
    raw = "HTTP Error 412: Client error '412 Precondition Failed' for url 'https://openshell.openshell.svc.cluster.local:8080'"
    assert agent_error_message(RuntimeError(raw), profile, "fr").startswith("L'agent Agent Science redémarre")
    assert agent_error_message(RuntimeError("HTTP Error 404: Client error '404 Not Found'"), profile, "en").startswith("The Science Agent is restarting")
    assert agent_error_message(RuntimeError("Agent error: quota"), profile, "fr") == "Agent error: quota"
