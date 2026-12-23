"""NeMo Guardrails (TrustyAI, RHOAI 3.5) — input/output rails with PII masking.

The user's message first goes through the precheck configs (guardrails_input_precheck_config_ids,
e.g. the preconfigured "injection" classifier, no LLM call), then through the main config.
Uses the server's `POST /v1/checks` endpoint (Colang 1.0 configs), which runs the
rails without generating an LLM answer and returns the processed text:
    request : {"model", "messages": [{"role": "user"|"assistant", "content"}], "guardrails": {"config_id"}}
    response: {"status": "passed" | "modified" | "blocked", "content": "<text after rails>", "rail": "<name>"}
A user message triggers the input rails, an assistant-only message the output rails.
Presidio masking replaces entities with <ENTITY_TYPE> placeholders; they are rewritten
as [ENTITY_TYPE]: the LLM answers nothing when its input contains "<IBAN_CODE>"-like
tags, and markdown renderers drop them as unknown HTML.
"""
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import httpx

from .config import AgentSettings

logger = logging.getLogger(__name__)

PLACEHOLDER = re.compile(r"<([A-Z][A-Z0-9_]*)>")

BLOCKED_MESSAGES = {
    "fr": "Désolé, cette requête a été bloquée par notre système de sécurité (NeMo Guardrails). "
          "Veuillez reformuler votre demande.",
    "en": "Sorry, this request was blocked by our safety system (NeMo Guardrails). "
          "Please rephrase your request.",
}
BLOCKED_MESSAGE = BLOCKED_MESSAGES["fr"]


def blocked_message(language: str | None) -> str:
    return BLOCKED_MESSAGES.get(language or "fr", BLOCKED_MESSAGE)


# Fail closed (GUARDRAILS_FAIL_OPEN=false): NeMo did not answer, the request is refused without being
# a judgement on it
UNAVAILABLE_MESSAGES = {
    "fr": "Les contrôles de sécurité (NeMo Guardrails) ne répondent pas pour le moment : la demande n'a pas "
          "été traitée. Réessayez dans un instant.",
    "en": "The safety checks (NeMo Guardrails) are not answering right now: the request was not processed. "
          "Please try again in a moment.",
}


def refusal_message(status: str | None, language: str | None) -> str:
    """What the user reads when the rails refuse: a block, or the checks being unavailable."""
    if status in ("error", "unavailable"):
        return UNAVAILABLE_MESSAGES.get(language or "fr", UNAVAILABLE_MESSAGES["fr"])
    return blocked_message(language)


@dataclass
class GuardrailResult:
    allowed: bool
    text: str
    status: str = "passed"  # passed | modified | blocked | skipped | error
    rail: Optional[str] = None
    error: Optional[str] = None

    @property
    def masked(self) -> bool:
        return self.status == "modified"

    def to_dict(self) -> Dict[str, Any]:
        return {"allowed": self.allowed, "status": self.status, "rail": self.rail, "error": self.error}


class Guardrails:
    def __init__(self, settings: AgentSettings):
        self.endpoint = settings.guardrails_endpoint.rstrip("/")
        self.config_id = settings.guardrails_config_id
        self.input_precheck_ids = [c.strip() for c in settings.guardrails_input_precheck_config_ids.split(",")
                                   if c.strip()]
        self.model = settings.guardrails_model
        self.timeout = settings.guardrails_timeout
        self.fail_open = settings.guardrails_fail_open

    @property
    def enabled(self) -> bool:
        return bool(self.endpoint)

    async def check_input(self, text: str) -> GuardrailResult:
        for config_id in self.input_precheck_ids:
            result = await self._check("user", text, config_id)
            if not result.allowed:
                return result
        return await self._check("user", text)

    async def check_output(self, text: str) -> GuardrailResult:
        return await self._check("assistant", text)

    async def _check(self, role: str, text: str, config_id: Optional[str] = None) -> GuardrailResult:
        if not self.enabled or not text:
            return GuardrailResult(True, text, status="skipped")

        payload = {
            "model": self.model,
            "messages": [{"role": role, "content": text}],
            "guardrails": {"config_id": config_id or self.config_id},
        }
        data = None
        for attempt in (1, 2):  # one retry: timeouts and 5xx happen while NeMo or the MaaS warms up
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    resp = await client.post(f"{self.endpoint}/v1/checks", json=payload)
                    resp.raise_for_status()
                    data = resp.json()
                break
            except Exception as e:
                transient = isinstance(e, httpx.TransportError) or (
                    isinstance(e, httpx.HTTPStatusError) and e.response.status_code >= 500)
                if attempt == 1 and transient:
                    continue
                kind = "input" if role == "user" else "output"
                error = f"{type(e).__name__}: {e}".rstrip(": ")
                logger.warning("NeMo %s rails call failed (%s): %s", kind,
                               "fail-open" if self.fail_open else "fail-closed", error)
                return GuardrailResult(self.fail_open, text, status="error", error=error)

        status = data.get("status", "passed")
        rail = data.get("rail")
        if status == "blocked":
            logger.info("NeMo blocked %s message (rail=%s)", role, rail)
            return GuardrailResult(False, text, status=status, rail=rail)
        content = data.get("content")
        if status == "modified" and content:
            logger.info("NeMo masked sensitive data in %s message", role)
            return GuardrailResult(True, PLACEHOLDER.sub(r"[\1]", content), status=status, rail=rail)
        return GuardrailResult(True, text, status="passed", rail=rail)
