"""A2A executor written with LangChain / LangGraph: the same contract as the domain agents
(shared/executor.py), another framework behind it, without OGX.

    model     ChatOpenAI on the OpenShift AI MaaS gateway (/v1/chat/completions) with the end user's
              MaaS key (metadata "model_key"): the profile's quota and metering apply as for the others
    tools     the MCP Gateway (langchain-mcp-adapters) with the end user's OpenShift token (metadata
              "user_token"): rights per tool and NeMo checks of arguments and results, as for the others;
              only the tools the user's access profile allows are offered
    session   LangGraph checkpointer in PostgreSQL (schema science_sessions, its own account: SESSIONS_DB_*), keyed by
              the A2A context id (the chat session, created and owned by the backend): the conversation
              survives the sandbox
    lessons   before each answer, this code (not the model) asks the memory server for the validated
              lessons close to the question and adds them to the instructions; the model may propose a
              new one (propose_lesson): a person validates it in the chat

Events are those of the domain agents: "response" artifact (through the output rails), tool_call /
tool_result / guardrails / governance status updates, and the final message metadata (output,
tool_calls, model, usage, prompt, guardrails, caller, duration_ms, profile, agent_id), plus
lessons_proposed (the lessons proposed in this answer, for the chat to show).
The user's token and key are never logged nor kept in the LangGraph state.
"""
import json
import logging
import os
import re
import time
from contextvars import ContextVar
from typing import Any, Dict, List, Optional

import httpx
from a2a.helpers.proto_helpers import new_task
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.tasks import TaskUpdater
from a2a.types import TaskState
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from openai import RateLimitError
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from shared import spiffe_auth, tracing
from shared.config import AgentSettings
from shared.executor import (CHAT_RULES_PROMPT, LANGUAGE_RULE_PROMPT, QUOTA_MESSAGES, WITHHELD_TOOLS_RULE, Profile,
                             _message, _metadata, _tool_trace)
from shared.guardrails import Guardrails, blocked_message, refusal_message
from shared.ogx_client import TOOL_TO_SERVER
from shared.prompts import PromptStore, render
from shared.streaming import AnswerStream

logger = logging.getLogger(__name__)
# the MCP client logs every gateway session id at INFO
logging.getLogger("mcp").setLevel(logging.WARNING)

_user_token: ContextVar[Optional[str]] = ContextVar("lc_user_token", default=None)
# The steps of the current request (model calls, tool calls), for its MLflow trace
_steps: ContextVar[Optional[List[Dict[str, Any]]]] = ContextVar("lc_steps", default=None)


def current_steps() -> List[Dict[str, Any]]:
    steps = _steps.get()
    if steps is None:
        steps = []
        _steps.set(steps)
    return steps

MODEL_BASE_URL = os.getenv("MODEL_BASE_URL", "")            # the MaaS gateway, ending with /v1
MODEL_NAME = os.getenv("MODEL_NAME", "llama-scout-17b")
MODEL_API_KEY = os.getenv("MODEL_API_KEY", "")              # platform key, when the user has none
MODEL_TLS_VERIFY = os.getenv("MODEL_TLS_VERIFY", "false").lower() == "true"
MODEL_TIMEOUT = float(os.getenv("MODEL_TIMEOUT", "120"))
LESSONS_TOOL = "search_lessons"
PROPOSE_TOOL = "propose_lesson"
MAX_STEPS = int(os.getenv("AGENT_MAX_STEPS", "12"))         # model calls + tool calls of one answer

# Llama sometimes ends its turn announcing the next tool call ("I will now try the scan method")
# instead of making it: the run continues once with ACT_NOW
ANNOUNCED = re.compile(r"\b(I will now|I'll now|I will (?:try|run|call|use|compute|retry|propose)|I'll (?:try|propose)|"
                       r"let me (?:try|run|call|use|compute|propose)|I (?:now )?propose a lesson|"
                       r"je vais (?:maintenant |donc )?(?:essayer|relancer|lancer|utiliser|calculer|appeler|refaire|proposer)|"
                       r"je (?:vous )?propose (?:une|la) leçon|je relance|nous allons (?:essayer|relancer|utiliser|proposer)|"
                       r"essayons|commençons|je vais commencer|let's (?:try|start|use|run))\b", re.I)
ACT_NOW = "Do it now: make the tool call you just announced, in this turn, instead of describing it."
# The rule "after a correction, propose a lesson" does not depend on the model's discipline: a
# calculation that did not converge, corrected by one that did, and no propose_lesson call
PROPOSE_NOW = ("A calculation that did not converge was corrected in this answer and no lesson was proposed: "
               "call propose_lesson now (short title, one-sentence rule, evidence with the values), then tell the "
               "user that a person must validate it.")
BARRIER_TOOL = "compute_reaction_barrier"
# The validated lessons given to the model, said under its answer when it did not cite them
LESSONS_USED = {"fr": "Leçon validée prise en compte : « {title} »", "en": "Validated lesson taken into account: “{title}”"}
ANNOUNCED_RETRIES = 3

# First in the system prompt: Llama skipped them at its end
LESSONS_RULE = ("VALIDATED LESSONS (learnt from earlier mistakes, approved by a person). They take precedence: "
                "when one fits the request, follow it (e.g. call the tool directly with the method it recommends) "
                "and start your answer by citing it by its title.\n{lessons}\n\n")


class LangChainExecutor(AgentExecutor):
    def __init__(self, settings: AgentSettings, profiles: Dict[str, Profile]):
        self.settings = settings
        self.profiles = profiles
        self.default_profile = next(iter(profiles))
        self.prompts = PromptStore(settings)
        self.guardrails = Guardrails(settings)
        self._pool: Optional[AsyncConnectionPool] = None
        self._checkpointer: Optional[AsyncPostgresSaver] = None

    # ---- A2A --------------------------------------------------------------------------------

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        started = time.time()
        updater = TaskUpdater(event_queue, context.task_id, context.context_id)
        if not context.current_task:
            history = [context.message] if context.message else []
            await event_queue.enqueue_event(new_task(
                context.task_id, context.context_id, TaskState.TASK_STATE_SUBMITTED, history=history))
        await updater.start_work()

        meta = _metadata(context)
        _steps.set([])
        token = meta.pop("user_token", None)
        _user_token.set(token)
        model_key = meta.pop("model_key", None) or MODEL_API_KEY
        profile_id = meta.get("profile") or self.default_profile
        profile = self.profiles.get(profile_id)
        if profile is None:
            await updater.reject(_message(f"Unknown profile '{profile_id}'", context))
            return
        user_text = context.get_user_input()
        if not user_text:
            await updater.reject(_message("Empty message.", context))
            return

        checked_input = await self.guardrails.check_input(user_text)
        await self._guardrails_event(updater, "input", checked_input.to_dict())
        if not checked_input.allowed:
            refusal = refusal_message(checked_input.status, meta.get("language"))
            await updater.reject(_message(refusal, context, metadata={
                "output": refusal, "guardrails": {"input": checked_input.to_dict()},
                **({"error": "guardrails_unavailable"} if checked_input.status == "error" else {})}))
            return

        try:
            if profile.withheld_tools(meta):
                await updater.update_status(TaskState.TASK_STATE_WORKING, _message("governance", metadata={
                    "event": "governance", "withheld_tools": profile.withheld_tools(meta)}))
            instructions, prompt_info = await self._instructions(profile, meta)
            tools = await self._tools(profile.offered_tools(meta), token)
            lessons = await self._validated_lessons(tools, checked_input.text, updater)
            tools = [t for t in tools if t.name != LESSONS_TOOL]      # read by this code, not by the model
            if lessons:
                instructions = LESSONS_RULE.format(lessons="\n".join(
                    f"- {lesson['title']}: {lesson['lesson']}" for lesson in lessons)) + instructions
                logger.info("Validated lessons applied: %s", [lesson["title"] for lesson in lessons])
            result = await self._answer(updater, instructions, checked_input.text, tools, model_key,
                                        context.context_id, lessons, meta.get("language") or "fr")

            checked_output = result["guardrails_output"]
            output = result["streamed_output"]
            if not checked_output["allowed"]:
                output = refusal_message(checked_output.get("status"), meta.get("language"))
            await self._guardrails_event(updater, "output", checked_output)
            final = {
                "output": output,
                "decision": {},
                "tool_calls": result["tool_calls"],
                "response_id": None,           # the session lives in the checkpointer (context id)
                "model": MODEL_NAME,
                "usage": result["usage"],
                "duration_ms": int((time.time() - started) * 1000),
                "profile": profile_id,
                "prompt": prompt_info,
                "guardrails": {"input": checked_input.to_dict(), "output": checked_output},
                "caller": spiffe_auth.current_caller(),
                "agent_id": self.settings.agent_id,
                "framework": "langgraph",
                "lessons_used": [lesson["title"] for lesson in lessons],
                "lessons_proposed": result["lessons_proposed"],
            }
            tracing.log_agent_trace(
                agent_id=self.settings.agent_id, profile=profile_id, model=MODEL_NAME,
                input_text=checked_input.text, output_text=output, tool_calls=result["tool_calls"],
                usage=result["usage"], response_id=None, duration_ms=final["duration_ms"],
                metadata={"prompt": prompt_info, "task_id": context.task_id, "context_id": context.context_id,
                          "guardrails": final["guardrails"], "framework": "langgraph",
                          "lessons_used": final["lessons_used"], **profile.tags},
                traceparent=meta.get("traceparent"), steps=current_steps(),
            )
            await updater.complete(_message(output, context, metadata=final))
        except RateLimitError as e:
            logger.warning("Agent %s: model call refused by the MaaS (%s)", self.settings.agent_id, e.status_code)
            refusal = QUOTA_MESSAGES.get(meta.get("language") or "fr", QUOTA_MESSAGES["fr"])
            await updater.reject(_message(refusal, context, metadata={"output": refusal, "error": "quota_exceeded"}))
        except Exception as e:
            logger.error("Agent %s/%s failed: %s", self.settings.agent_id, profile_id, e, exc_info=True)
            await updater.failed(_message(f"Agent error: {e}", context))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()

    # ---- pieces ---------------------------------------------------------------------------------

    async def _instructions(self, profile: Profile, meta: Dict[str, Any]) -> tuple[str, Dict[str, Any]]:
        """The profile's prompt (or the session's), the chat rules and the language rule."""
        if meta.get("instructions_override"):
            base, prompt_info = meta["instructions_override"], {"name": profile.prompt, "version": None,
                                                                "source": "session"}
        else:
            prompt = await self.prompts.get(profile.prompt, meta.get("prompt_alias"))
            base, prompt_info = prompt.text, prompt.info()
        rules = await self.prompts.get(CHAT_RULES_PROMPT)
        instructions = render(rules.text, agent_instructions=base) if rules.text else base
        if profile.withheld_tools(meta):
            instructions += WITHHELD_TOOLS_RULE.format(tools=", ".join(profile.withheld_tools(meta)))
        if meta.get("language"):
            rule = await self.prompts.get(LANGUAGE_RULE_PROMPT)
            if rule.text:
                instructions += render(rule.text, lang_name="English" if meta["language"] == "en" else "French")
        return instructions, prompt_info

    async def _tools(self, offered: List[str], token: Optional[str]) -> list:
        """The MCP Gateway's tools the profile offers, called with the user's token (never stored)."""
        if not offered or not self.settings.mcp_gateway_url:
            return []
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        client = MultiServerMCPClient({"gateway": {"transport": "streamable_http",
                                                   "url": self.settings.mcp_gateway_url, "headers": headers}})
        return [t for t in await client.get_tools() if t.name in offered]

    async def _validated_lessons(self, tools: list, question: str, updater: TaskUpdater) -> List[Dict[str, Any]]:
        """The validated lessons close to the question (memory server), called by this code."""
        search = next((t for t in tools if t.name == LESSONS_TOOL), None)
        if search is None:
            return []
        try:
            raw = await search.ainvoke({"query": question[:500], "limit": 3})
            found = json.loads(_text(raw))
        except Exception as e:                      # no memory: answer without lessons
            logger.warning("Lessons unavailable: %s", type(e).__name__)
            return []
        lessons = found.get("lessons", []) if found.get("success", True) else []
        current_steps().append({"type": "tool", "name": LESSONS_TOOL, "server": TOOL_TO_SERVER.get(LESSONS_TOOL, ""),
                            "arguments": {"query": question[:500], "limit": 3}, "end_ns": time.time_ns(),
                            "output": json.dumps([{k: l.get(k) for k in ("title", "lesson", "similarity")} for l in lessons],
                                                 ensure_ascii=False)})
        await updater.update_status(TaskState.TASK_STATE_WORKING, _message(LESSONS_TOOL, metadata={
            "event": "tool_result", "name": LESSONS_TOOL, "server": "memory-server", "status": "completed",
            "arguments": json.dumps({"query": question[:200]}, ensure_ascii=False)}))
        return lessons

    def _model(self, model_key: str) -> ChatOpenAI:
        # Not streamed: the MaaS (vLLM, Llama 4 tool parser) sends broken tool calls in streaming mode
        # (a call named after the first letter of the text); the answer is sent once it is complete
        return ChatOpenAI(
            base_url=MODEL_BASE_URL, api_key=model_key or "none", model=MODEL_NAME, temperature=0,
            max_tokens=self.settings.ogx_max_tokens, timeout=MODEL_TIMEOUT, max_retries=1, streaming=False,
            model_kwargs={"parallel_tool_calls": False},
            http_async_client=httpx.AsyncClient(verify=MODEL_TLS_VERIFY, timeout=MODEL_TIMEOUT))

    async def checkpointer(self) -> Optional[AsyncPostgresSaver]:
        """The session store (its tables are created by the install job: setup_sessions.py)."""
        conninfo = sessions_conninfo()
        if not conninfo:
            return None
        if self._checkpointer is None:
            self._pool = AsyncConnectionPool(conninfo, max_size=5, open=False, kwargs={
                "autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
            await self._pool.open()
            self._checkpointer = AsyncPostgresSaver(self._pool)
        return self._checkpointer

    async def _answer(self, updater: TaskUpdater, instructions: str, message: str, tools: list,
                      model_key: str, thread_id: str, lessons: Optional[List[Dict[str, Any]]] = None,
                      language: str = "fr") -> Dict[str, Any]:
        """One LangGraph run, streamed: text through the output rails, tool activity as status updates."""
        agent = create_agent(self._model(model_key), tools=tools, system_prompt=instructions,
                             checkpointer=await self.checkpointer())
        answer = AnswerStream(updater, self.guardrails, self.settings.guardrails_buffer_output)
        tool_calls: List[Dict[str, Any]] = []
        lessons_proposed: List[Dict[str, Any]] = []
        usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        texts: List[str] = []
        config = {"configurable": {"thread_id": thread_id}, "recursion_limit": MAX_STEPS}
        request = HumanMessage(message)
        arguments: Dict[str, Any] = {}               # of each tool call, shown with its result
        converged: List[bool] = []                   # of the barrier calculations of this answer
        steps = current_steps()                      # the trace: every model call and tool call, in order
        for attempt in range(1 + ANNOUNCED_RETRIES):
            final_text = ""
            async for mode, data in agent.astream({"messages": [request]}, config, stream_mode=["messages", "updates"]):
                if mode == "messages":
                    chunk, info = data
                    if isinstance(chunk, AIMessageChunk) and info.get("langgraph_node") == "model" \
                            and chunk.content and not chunk.tool_call_chunks:
                        await answer.add(_text(chunk.content))
                    continue
                for update in data.values():
                    for msg in (update or {}).get("messages", []):
                        if isinstance(msg, AIMessage):
                            for bad in msg.invalid_tool_calls:
                                logger.warning("Model call: invalid tool call %s (%s)", bad.get("name"), bad.get("error"))
                            for key in usage:
                                usage[key] += (msg.usage_metadata or {}).get(key, 0)
                            for call in msg.tool_calls:
                                arguments[call.get("id")] = call.get("args")
                                await self._tool_event(updater, "tool_call", call["name"], call.get("args"))
                            steps.append({"type": "model", "model": MODEL_NAME, "usage": dict(msg.usage_metadata or {}),
                                          "text": _text(msg.content), "end_ns": time.time_ns(),
                                          "tool_calls": [{"name": c["name"], "arguments": c.get("args")} for c in msg.tool_calls]})
                            # the text the model writes with a tool call (e.g. the results before a lesson
                            # is proposed) is part of the answer too
                            if msg.content:
                                texts.append(_text(msg.content))
                            if msg.content and not msg.tool_calls:
                                final_text = _text(msg.content)
                        elif isinstance(msg, ToolMessage):
                            output = _text(msg.content)
                            error = msg.status == "error"
                            tool_calls.append({"name": msg.name, "server": TOOL_TO_SERVER.get(msg.name, ""),
                                               "error": output if error else None})
                            steps.append({"type": "tool", "name": msg.name, "server": TOOL_TO_SERVER.get(msg.name, ""),
                                          "arguments": arguments.get(msg.tool_call_id), "output": output[:4000],
                                          "error": output if error else None, "end_ns": time.time_ns()})
                            await self._tool_event(updater, "tool_result", msg.name, arguments.get(msg.tool_call_id),
                                                   output, error)
                            if msg.name == PROPOSE_TOOL and not error:
                                lessons_proposed += _proposed(output)
                            if msg.name == BARRIER_TOOL and not error:
                                converged.append(_converged(output))
            corrected = False in converged and True in converged[converged.index(False):]
            if attempt == ANNOUNCED_RETRIES:
                break
            if corrected and not lessons_proposed and any(t.name == PROPOSE_TOOL for t in tools):
                logger.info("A corrected calculation without a lesson: asking for it")
                request = HumanMessage(PROPOSE_NOW)
            elif tools and final_text and ANNOUNCED.search(final_text):
                logger.info("The model announced a tool call without making it: continuing the run")
                request = HumanMessage(ACT_NOW)
            else:
                break
        text = "\n\n".join(texts)
        uncited = [lesson["title"] for lesson in lessons or [] if lesson["title"] not in text]
        if text and uncited:
            line = LESSONS_USED.get(language, LESSONS_USED["fr"])
            texts.append("\n".join(line.format(title=title) for title in uncited))
        await answer.finish("\n\n".join(texts))
        return {"streamed_output": answer.text, "guardrails_output": answer.verdict, "tool_calls": tool_calls,
                "usage": usage, "lessons_proposed": lessons_proposed}

    async def _tool_event(self, updater: TaskUpdater, kind: str, name: str, arguments: Any = None,
                          output: Optional[str] = None, error: bool = False) -> None:
        event = {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False) if arguments else None,
                 "output": output, "error": output if error else None}
        await updater.update_status(TaskState.TASK_STATE_WORKING, _message(name, metadata={
            "event": kind, "name": name, "server": TOOL_TO_SERVER.get(name, ""),
            "status": "failed" if error else ("completed" if kind == "tool_result" else "in_progress"),
            **_tool_trace(event)}))

    async def _guardrails_event(self, updater: TaskUpdater, stage: str, result: Dict[str, Any]) -> None:
        if self.guardrails.enabled:
            await updater.update_status(TaskState.TASK_STATE_WORKING, _message(f"guardrails {stage}", metadata={
                "event": "guardrails", "stage": stage, "status": result.get("status"), "rail": result.get("rail")}))


def sessions_conninfo() -> str:
    """Connection of the session store: the sessions account, limited to its schema (search_path)."""
    if os.getenv("SESSIONS_DATABASE_URL"):
        return os.environ["SESSIONS_DATABASE_URL"]
    if not os.getenv("SESSIONS_DB_HOST"):
        return ""
    return make_conninfo(host=os.environ["SESSIONS_DB_HOST"], port=os.getenv("SESSIONS_DB_PORT", "5432"),
                         dbname=os.environ["SESSIONS_DB_NAME"], user=os.environ["SESSIONS_DB_USER"],
                         password=os.environ["SESSIONS_DB_PASSWORD"], sslmode=os.getenv("SESSIONS_DB_SSLMODE", "prefer"),
                         connect_timeout=10)


def _text(content: Any) -> str:
    """The text of a message content or tool result (a string, or a list of content blocks)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in content)
    return str(content or "")


def _converged(output: str) -> bool:
    """Whether a compute_reaction_barrier result converged (False when unreadable)."""
    try:
        return bool(json.loads(output).get("converged"))
    except (ValueError, AttributeError):
        return False


def _proposed(output: str) -> List[Dict[str, Any]]:
    """The lesson a propose_lesson result created, as the chat shows it."""
    try:
        lesson = json.loads(output).get("lesson") or {}
    except (ValueError, AttributeError):
        return []
    return [{k: lesson.get(k) for k in ("id", "title", "lesson", "evidence")}] if lesson.get("id") else []
