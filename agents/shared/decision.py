"""The decision that ends the processing of a case (A2A metadata mode=process).

Once the workflow tools have returned (executor), the agent receives final_request(): write the
analysis, then one JSON block. parse_decision() reads that block back; the backend saves it
(backend/app/services/decisions.py) and shows it to the reviewer (backend/app/services/review.py):

    recommendation  one of the decision values sent by the backend (metadata "decision_values")
    confidence      0.0 to 1.0
    reasoning       2 to 4 sentences, in French (the language of the business users)
    reasoning_en    the same reasoning in English (shown to English readers)
    review          only when the recommendation hands the case to a person (metadata "review_decision"):
                      reasons     why a person must decide (reasons_en: the same in English)
                      checks      what the reviewer should verify, the most important first (checks_en)
                      suggestion  the decision the agent leans to (one of metadata "human_decisions"), or null

An answer without a readable block has no recommendation: the backend then hands the case to a reviewer.
A value written another way ("Approve", "Manual review", "réexpédier") is read as the decision value it
names. When workflow steps failed, final_request() says so: the agent must not guess their results.

The block is read from the answer the output rails let through (personal data masked). The rails can
take a decision value for personal data (GLiNER reads "rembourser" as a name: "[PERSON]"):
parse_masked_decision() then takes the recommendation from the model's own answer.
"""
import json
import logging
import re
import unicodedata
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

FINAL_REQUEST = """{status} This request comes from the automated processing
pipeline, not from a chat: write your analysis based on the tool results{optional}, then end your
answer with exactly one JSON code block:
```json
{{"recommendation": <one of {values}>, "confidence": <number between 0.0 and 1.0>, "reasoning": "<2 to 4 sentences, in French>", "reasoning_en": "<the same reasoning in English>", "review": null}}
```{review}"""

REVIEW_REQUEST = """
When your recommendation is "{review_decision}", a person decides: replace null in "review" with
{{"reasons": ["<why a person must decide, in French>"], "reasons_en": ["<the same reasons in English>"], "checks": ["<a fact the reviewer should verify, in French>"], "checks_en": ["<the same checks in English>"], "suggestion": <the decision you would take if you had to, one of {human_decisions} (never "{review_decision}"), or null>}}"""

ALL_STEPS_DONE = "All workflow tools have returned."
STEPS_FAILED = ("These workflow steps failed, their results are missing: {steps}. Do not guess what they would "
                "have returned.{review}")
STEPS_FAILED_REVIEW = ' Recommend "{review_decision}" and give the failed steps as the first reason.'

_CODE_BLOCK = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.DOTALL)
_TRAILING_COMMA = re.compile(r",\s*([}\]])")
REASONING_MAX = 1000   # reasoning kept when the answer has no decision block


def _quoted(values: List[str]) -> str:
    return ", ".join(f'"{v}"' for v in values)


def final_request(decision_values: List[str], review_decision: Optional[str] = None,
                  human_decisions: Optional[List[str]] = None, optional_tools: Optional[List[str]] = None,
                  failed_steps: Optional[List[str]] = None) -> str:
    """The last request of the processing: the analysis and the decision block."""
    optional = f" (you may use {', '.join(optional_tools)} if useful)" if optional_tools else ""
    review = REVIEW_REQUEST.format(review_decision=review_decision, human_decisions=_quoted(human_decisions or [])) \
        if review_decision else ""
    status = ALL_STEPS_DONE
    if failed_steps:
        status = STEPS_FAILED.format(steps=", ".join(failed_steps), review=STEPS_FAILED_REVIEW.format(
            review_decision=review_decision) if review_decision else "")
    return FINAL_REQUEST.format(status=status, values=_quoted(decision_values), optional=optional, review=review)


def parse_decision(answer: str) -> Dict[str, Any]:
    """The decision block of the agent's answer (the last one if there are several)."""
    data = next((d for d in map(_loads, reversed(_CODE_BLOCK.findall(answer or ""))) if _is_decision(d)), None)
    if data is None:
        data = _loads(_braces_around(answer or "", '"recommendation"'))
    if not _is_decision(data):
        return {"recommendation": None, "confidence": 0.0, "reasoning": (answer or "").strip()[-REASONING_MAX:]}
    return {
        "recommendation": str(data["recommendation"]),
        "confidence": _confidence(data.get("confidence")),
        "reasoning": str(data.get("reasoning") or ""),
        "reasoning_en": str(data.get("reasoning_en") or ""),
        "review": _review(data.get("review")),
    }


def parse_masked_decision(shown: str, raw: str, decision_values: List[str],
                          human_decisions: Optional[List[str]] = None) -> Dict[str, Any]:
    """The decision of an answer that went through the output rails (shown: the masked answer, raw: the
    model's own). When the masked block has no valid decision value, the recommendation and the
    confidence come from the raw block: a decision value or a number, no personal data. The texts
    (reasoning, review) always come from the masked answer: they are shown to the users."""
    decision = canonical(parse_decision(shown), decision_values, human_decisions)
    if decision["recommendation"] in decision_values or not raw:
        return decision
    original = canonical(parse_decision(raw), decision_values, human_decisions)
    if original["recommendation"] not in decision_values:
        return decision
    logger.warning("The output rails masked the decision value (%s): taken from the model's answer (%s)",
                   decision["recommendation"], original["recommendation"])
    if decision["recommendation"] is None:
        logger.warning("The masked answer has no readable decision block: its reasoning and review are lost")
    return {**decision, "recommendation": original["recommendation"], "confidence": original["confidence"]}


def canonical(decision: Dict[str, Any], decision_values: List[str],
              human_decisions: Optional[List[str]] = None) -> Dict[str, Any]:
    """The recommendation (and the review suggestion) written as the decision value they name."""
    decision = {**decision, "recommendation": _as_value(decision.get("recommendation"), decision_values)}
    if decision.get("review") and decision["review"].get("suggestion"):
        suggestion = _as_value(decision["review"]["suggestion"], list(human_decisions or decision_values))
        decision["review"] = {**decision["review"], "suggestion": suggestion}
    return decision


def _as_value(value: Optional[str], values: List[str]) -> Optional[str]:
    if value is None or value in values:
        return value
    return {_key(v): v for v in values}.get(_key(value), value)


def _key(value: str) -> str:
    """Approve, "Manual review", réexpédier -> approve, manual_review, reexpedier"""
    text = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode()
    return re.sub(r"[\s\-]+", "_", text.strip().strip('"').casefold())


def _is_decision(data: Any) -> bool:
    return isinstance(data, dict) and bool(data.get("recommendation"))


def _loads(raw: Optional[str]) -> Any:
    """json.loads that also accepts trailing commas (a frequent LLM slip); None when unreadable."""
    if not raw:
        return None
    for text in (raw, _TRAILING_COMMA.sub(r"\1", raw)):
        try:
            return json.loads(text.strip())
        except ValueError:
            continue
    return None


def _braces_around(text: str, key: str) -> Optional[str]:
    """The JSON object written without a code block that contains `key`."""
    start = text.rfind("{", 0, max(text.find(key), 0))
    if start == -1:
        return None
    depth, in_string, escaped = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if escaped:
            escaped = False
        elif c == "\\":
            escaped = True
        elif c == '"':
            in_string = not in_string
        elif not in_string and c in "{}":
            depth += 1 if c == "{" else -1
            if depth == 0:
                return text[start:i + 1]
    return None


def _confidence(value: Any) -> float:
    """0.0 to 1.0 (85 and "85%" are read as 0.85)."""
    try:
        number = float(str(value).rstrip("% "))
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(number / 100 if number > 1 else number, 1.0))


def _review(value: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(value, dict):
        return None
    texts = lambda key: [str(v) for v in value.get(key) or [] if v] if isinstance(value.get(key), list) else []
    suggestion = value.get("suggestion")
    return {"reasons": texts("reasons"), "reasons_en": texts("reasons_en"),
            "checks": texts("checks"), "checks_en": texts("checks_en"),
            "suggestion": str(suggestion) if suggestion else None}
