"""Processing of a case by its domain's A2A agent (the "Process" button of a case page).

POST /api/v1/<domain>/<id>/process marks the case "processing", starts process_case() in the background
(app/services/background.py) and returns at once; the page polls the case. The job:

  1. sends the processing request to the domain's agent (A2A): the prompt file of the domain, the case
     data, the tools of the guided workflow (run in this order) and the decision values;
  2. checks the agent's decision against its tools (checked()) and saves it with the status that follows
     (app/services/decisions.py). The case goes to a person whatever the agent decided when a tool removed
     instructions aimed at the AI from a document (prompt injection, MCP servers' shared/injection.py),
     a required step failed, a tool returned the data of another case, the decision contradicts the
     tools (the domain's `consistency`), or the decision is unreadable;
  3. keeps the processing steps (each tool call and its output) in the case metadata, for the page;
  4. embeds the case document, so that later cases find it as a precedent (app/services/embeddings.py);
  5. for claims, records the types of personal data found in the documents (app/services/pii_report.py).

The whole processing is one MLflow trace (session "<entity>-<id>"): the agent's spans join it.
"""
import asyncio
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import get_profile
from app.core.prompts import load_prompt
from app.domains import DomainSpec
from app.domains.spec import Issue, Text, ToolOutputs
from app.services import decisions
from app.services.a2a_client import get_a2a_client
from app.services.cases import case_data, case_number
from app.services.embeddings import embed_case_document
from app.services.maas_keys import agent_credentials
from app.services.pii_report import record_personal_data
from app.services.turn_trace import TurnTrace

logger = logging.getLogger(__name__)

# Why the platform hands a case to a person whatever the agent decided, in French (the business users)
# and English (the English UI), with what the reviewer should check first
INJECTION = (("Le document contient {count} instruction(s) destinée(s) à l'IA, retirée(s) avant l'analyse "
              "(tentative de manipulation) : vérifier le document avant de décider.",
              "The document contains {count} instruction(s) aimed at the AI, removed before the analysis "
              "(manipulation attempt): check the document before deciding."),
             ("Ouvrir le document et lire l'instruction retirée", "Open the document and read the removed instruction"))
STEPS_FAILED = (("Étape(s) du traitement en échec : {steps}. La décision de l'agent repose sur des informations "
                 "incomplètes.",
                 "Processing step(s) failed: {steps}. The agent's decision rests on incomplete information."),
                ("Vérifier ce que ces étapes devaient apporter : {steps}", "Check what these steps were to provide: {steps}"))
OTHER_CASE = (("L'outil {tool} a renvoyé les données d'un autre dossier ({other}) : elles ne concernent pas ce dossier.",
               "The tool {tool} returned the data of another case ({other}): they are not about this case."),
              ("Vérifier les résultats de {tool} pour ce dossier", "Check the results of {tool} for this case"))
INVALID_DECISION = (("La décision de l'agent est illisible ou n'est pas une valeur possible ({value}).",
                     "The agent's decision is unreadable or not a possible value ({value})."),
                    ("Lire l'analyse de l'agent", "Read the agent's analysis"))
# Fields of the tools' outputs that name the case (or the claimant) they are about
CASE_REFERENCES = (("claim_number",), ("document_id",), ("number",), ("tender", "number"), ("reclamation", "number"))


class ChecksUnavailable(RuntimeError):
    """The agent refused the processing because its safety checks (NeMo Guardrails) did not answer."""


# A processing refused because the safety checks did not answer is asked again after these waits (the
# job keeps the user's identity), the case showing it is waiting; after the last one it fails
CHECKS_RETRY_SECONDS = (60, 120, 300, 600, 900)


def job_name(spec: DomainSpec, case_id) -> str:
    return f"process-{spec.entity}-{case_id}"


def processing_request(spec: DomainSpec, case) -> str:
    """The message sent to the agent: what to do (prompt file) and the case data.

    Not the document: the agent reads it with the document tool of the workflow, whose result has the
    instructions aimed at the AI removed (MCP servers' shared/injection.py). Sent here as it is, such
    an instruction would reach the model, and NeMo's input rail would refuse the whole request.
    """
    lines = [load_prompt(spec.message_file), "", f"# {spec.label} {case_number(spec, case)}"]
    lines += [f"- {key}: {value}" for key, value in case_data(spec, case).items() if value not in (None, "")]
    return "\n".join(lines)


def processing_steps(tool_calls: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The tool calls of the agent, as shown in the processing timeline of the case page."""
    steps = []
    for call in tool_calls:
        try:
            output = json.loads(call.get("output") or "null")
        except (TypeError, ValueError):
            output = {"raw_text": call.get("output")}
        if not isinstance(output, dict):
            output = {"result": output}
        seconds = output.get("processing_time_seconds")
        steps.append({
            "step_name": call.get("name", "unknown"),
            "status": "failed" if call.get("error") else "completed",
            "duration_ms": int(seconds * 1000) if isinstance(seconds, (int, float)) else None,
            "output_data": output,
            "error_message": call.get("error"),
        })
    return steps


def instructions_removed(steps: List[Dict[str, Any]]) -> int:
    """How many instructions aimed at the AI the tools removed from the documents."""
    return sum(step["output_data"].get("security", {}).get("instructions_removed", 0) for step in steps)


def failed_steps(spec: DomainSpec, steps: List[Dict[str, Any]]) -> List[str]:
    """The required tools that ran and failed (error, or an output with success false), never successfully.
    A tool the agent did not call at all is not counted: the agent may not have needed it."""
    ok = {s["step_name"] for s in steps if s["status"] == "completed" and s["output_data"].get("success") is not False}
    ran = {s["step_name"] for s in steps}
    return [tool for tool in spec.required_tools if tool in ran and tool not in ok]


def other_cases(spec: DomainSpec, case, outputs: ToolOutputs) -> List[Tuple[str, str]]:
    """(tool, reference) for each tool output about another case, or another claimant, than this one.
    The model types the tools' arguments: a wrong number gives the facts of another case."""
    number, found = case_number(spec, case), []
    for tool, output in outputs.items():
        for path in CASE_REFERENCES:
            value = output
            for key in path:
                value = value.get(key) if isinstance(value, dict) else None
            if isinstance(value, str) and value and value != number:
                found.append((tool, value))
                break
    claimant = getattr(case, "user_id", None)
    user = ((outputs.get("retrieve_user_info") or {}).get("user_info") or {}).get("user_id") \
        or (outputs.get("retrieve_user_info") or {}).get("user_id")
    if claimant and isinstance(user, str) and user and user != claimant:
        found.append(("retrieve_user_info", user))
    return found


def _issue(issue: Issue, **values) -> Issue:
    (reason_fr, reason_en), (check_fr, check_en) = issue
    return (reason_fr.format(**values), reason_en.format(**values)), (check_fr.format(**values), check_en.format(**values))


def checked(spec: DomainSpec, case, decision: Dict[str, Any], tool_calls: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The agent's decision, or a review when its tools say it cannot stand (see the module doc)."""
    steps = processing_steps(tool_calls)
    outputs = {step["step_name"]: step["output_data"] for step in steps}
    issues: List[Issue] = []
    removed = instructions_removed(steps)
    if removed:
        issues.append(_issue(INJECTION, count=removed))
    failed = failed_steps(spec, steps)
    if failed:
        issues.append(_issue(STEPS_FAILED, steps=", ".join(failed)))
    issues += [_issue(OTHER_CASE, tool=tool, other=other) for tool, other in other_cases(spec, case, outputs)]
    value = decision.get("recommendation")
    if value not in spec.decision_values:
        issues.append(_issue(INVALID_DECISION, value=value or "-"))
    else:
        issues += spec.consistency(outputs, value)
    if not issues:
        return decision
    logger.warning("%s %s handed to a person: %s", spec.label, case_number(spec, case),
                   " | ".join(reason_en for (_, reason_en), _ in issues))
    return hand_over(spec, decision, issues)


def hand_over(spec: DomainSpec, decision: Dict[str, Any], issues: List[Issue]) -> Dict[str, Any]:
    """The agent's decision turned into a review: the platform's reasons first, then the agent's own."""
    review = dict(decision.get("review") or {})

    def first(key: str, texts: List[Text]) -> None:
        mine_fr, mine_en = review.get(key) or [], review.get(f"{key}_en") or review.get(key) or []
        review[key] = [fr for fr, _ in texts] + mine_fr
        review[f"{key}_en"] = [en for _, en in texts] + mine_en

    first("reasons", [reason for reason, _ in issues])
    first("checks", [check for _, check in issues])
    agent_choice = decision.get("recommendation")
    if agent_choice in spec.human_decisions:      # what the agent had decided becomes its suggestion
        review["suggestion"] = agent_choice
    return {**decision, "recommendation": spec.review_decision, "review": review}


async def ask_agent(spec: DomainSpec, case, request: str, prompt_alias: Optional[str] = None,
                    session: Optional[str] = None) -> Dict[str, Any]:
    """Run the processing task on the domain's A2A agent; returns the agent's final answer.

    prompt_alias: version of the agent's prompt (registry alias, default "production"; evaluations);
    session: MLflow session of the trace (default "<entity>-<id>", the case's processings).
    """
    profile = get_profile(spec.agent_profile)
    if profile is None or not profile.a2a_url:
        raise RuntimeError(f"The {spec.name} agent is not deployed")
    session = session or f"{spec.entity}-{case.id}"
    trace = TurnTrace(f"process | {spec.entity} {case_number(spec, case)}", {"message": request}, session_id=session)
    metadata = {
        "profile": profile.id,
        "mode": "process",
        "tools": spec.processing_tools,
        "decision_values": spec.decision_values,
        "review_decision": spec.review_decision,      # with it, the agent writes the brief for the reviewer
        "human_decisions": spec.human_decisions,
        **await agent_credentials(),     # the user's token (MCP Gateway) and MaaS key (models)
    }
    if prompt_alias:
        metadata["prompt_alias"] = prompt_alias
    traceparent = trace.start_a2a(profile.id)
    if traceparent:
        metadata["traceparent"] = traceparent
    result: Dict[str, Any] = {}
    try:
        result = await get_a2a_client().send(base_url=profile.a2a_url, message=request,
                                             context_id=session, metadata=metadata)
        if result.get("status") != "completed":
            if result.get("error") == "guardrails_unavailable":
                raise ChecksUnavailable(result.get("output") or "the safety checks did not answer")
            raise RuntimeError(result.get("output") or f"agent task {result.get('status')}")
        return {**result, "trace": trace.link()}
    except Exception as e:
        trace.add({"type": "error", "message": str(e)})
        raise
    finally:
        trace.finish(result.get("output", ""), {"agent_id": profile.id, "a2a": result.get("a2a")})


async def ask_agent_until_checked(db: AsyncSession, spec: DomainSpec, case) -> Dict[str, Any]:
    """ask_agent(), asked again while the safety checks are unavailable (CHECKS_RETRY_SECONDS): the
    case stays "processing" with metadata processing_notice (attempt, next try) for the UI."""
    for attempt, wait in enumerate((*CHECKS_RETRY_SECONDS, None), start=1):
        try:
            result = await ask_agent(spec, case, processing_request(spec, case))
        except ChecksUnavailable as e:
            if wait is None:
                raise RuntimeError(f"{e} ({attempt} attempts)") from e
            retry_at = datetime.now(timezone.utc) + timedelta(seconds=wait)
            logger.warning("%s %s: safety checks unavailable, attempt %d, next at %s",
                           spec.entity, case.id, attempt, retry_at.isoformat())
            case.meta = {**(case.meta or {}), "processing_notice": {
                "reason": "guardrails_unavailable", "attempt": attempt, "retry_at": retry_at.isoformat()}}
            await db.commit()
            await asyncio.sleep(wait)
            continue
        if (case.meta or {}).get("processing_notice"):
            case.meta = {**case.meta, "processing_notice": None}
        return result
    raise RuntimeError("unreachable")


async def process_case(db: AsyncSession, spec: DomainSpec, case_id) -> None:
    """Background job: the agent processes the case, its decision is saved (see the module doc)."""
    case = await db.get(spec.model, case_id)
    started = time.monotonic()
    try:
        result = await ask_agent_until_checked(db, spec, case)
        decision = checked(spec, case, result.get("decision") or {}, result.get("tool_calls", []))
        await decisions.save_agent_decision(db, spec, case, decision, result.get("model"))
        case.meta = {**(case.meta or {}),
                     "processing_steps": processing_steps(result.get("tool_calls", [])),
                     "usage": result.get("usage") or {},
                     "response_id": result.get("response_id"),
                     "trace": result.get("trace"),
                     "processing_error": None}
        case.processed_at = datetime.now(timezone.utc)
        case.total_processing_time_ms = int((time.monotonic() - started) * 1000)
        await db.commit()
    except Exception as e:
        logger.exception("Processing of %s %s failed", spec.entity, case_id)
        await db.rollback()
        case = await db.get(spec.model, case_id)
        case.status = "failed"
        # shown on the case page, e.g. the agent's message when the MaaS quota of the profile is used up
        case.meta = {**(case.meta or {}), "processing_error": str(e)[:500], "processing_notice": None}
        await db.commit()
        return
    logger.info("%s %s processed: %s", spec.label, case_number(spec, case), case.status)
    await embed_case_document(db, spec, case.id)
    if spec.pii_report:
        await record_personal_data(db, case)
