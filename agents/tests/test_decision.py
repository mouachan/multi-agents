"""The decision block that ends a processing (shared/decision.py).

From the repository root:
    podman run --rm -v ./agents:/src:ro,Z -w /src registry.access.redhat.com/ubi9/python-312 \
      bash -c "pip install -q -r shared/requirements.txt pytest pytest-asyncio && python -m pytest -q tests -p no:cacheprovider"
"""
from shared.decision import final_request, parse_decision, parse_masked_decision


def test_the_request_lists_the_decisions_and_asks_for_the_brief_only_for_a_review():
    request = final_request(["approve", "deny", "manual_review"], "manual_review", ["approve", "deny"])
    assert '"approve", "deny", "manual_review"' in request
    assert 'When your recommendation is "manual_review"' in request and '"suggestion"' in request
    assert "When your recommendation" not in final_request(["go", "no_go"])


def test_a_review_decision_comes_with_its_brief():
    answer = """The invoice is missing.
```json
{"recommendation": "manual_review", "confidence": 0.55, "reasoning": "Facture absente.",
 "reasoning_en": "Invoice missing.",
 "review": {"reasons": ["No invoice"], "checks": ["Ask for the invoice", ""], "suggestion": "approve"}}
```"""
    assert parse_decision(answer) == {
        "recommendation": "manual_review", "confidence": 0.55, "reasoning": "Facture absente.",
        "reasoning_en": "Invoice missing.",
        "review": {"reasons": ["No invoice"], "reasons_en": [], "checks": ["Ask for the invoice"], "checks_en": [],
                   "suggestion": "approve"},
    }


def test_the_review_texts_come_in_english_too():
    answer = ('```json\n{"recommendation": "manual_review", "confidence": 0.5, "review": {'
              '"reasons": ["Facture absente"], "reasons_en": ["No invoice"], "checks": ["Demander la facture"], '
              '"checks_en": ["Ask for the invoice"], "suggestion": "approve"}}\n```')
    review = parse_decision(answer)["review"]
    assert review["reasons_en"] == ["No invoice"] and review["checks_en"] == ["Ask for the invoice"]
    assert '"reasons_en"' in final_request(["approve", "manual_review"], "manual_review", ["approve"])


def test_failed_steps_are_named_in_the_request():
    request = final_request(["approve", "deny", "manual_review"], "manual_review", ["approve", "deny"],
                            failed_steps=["ocr_document", "retrieve_user_info"])
    assert "ocr_document, retrieve_user_info" in request and "All workflow tools have returned" not in request
    assert 'Recommend "manual_review"' in request
    assert "All workflow tools have returned" in final_request(["go", "no_go"])


def test_a_decision_value_written_another_way_is_read_as_that_value():
    shown = ('```json\n{"recommendation": "Manual Review", "confidence": 0.6, '
             '"review": {"reasons": ["x"], "suggestion": "Approve"}}\n```')
    decision = parse_masked_decision(shown, shown, ["approve", "deny", "manual_review"], ["approve", "deny"])
    assert decision["recommendation"] == "manual_review" and decision["review"]["suggestion"] == "approve"
    accented = '```json\n{"recommendation": "réexpédier", "confidence": 0.9}\n```'
    assert parse_masked_decision(accented, accented, POSTAL)["recommendation"] == "reexpedier"


def test_common_model_slips_are_accepted():
    # no code block, a trailing comma, a confidence in percent
    decision = parse_decision('Decision: {"recommendation": "go", "confidence": "85%", "reasoning": "ok",}')
    assert decision["recommendation"] == "go" and decision["confidence"] == 0.85 and decision["review"] is None


def test_the_last_block_wins():
    answer = '```json\n{"recommendation": "deny"}\n```\nCorrection:\n```json\n{"recommendation": "approve"}\n```'
    assert parse_decision(answer)["recommendation"] == "approve"


def test_an_answer_without_a_block_has_no_recommendation():
    # the backend then hands the case to a reviewer, with the answer as the reasoning
    assert parse_decision("I could not decide.") == {
        "recommendation": None, "confidence": 0.0, "reasoning": "I could not decide."}


POSTAL = ["rembourser", "reexpedier", "rejeter", "escalader"]


def test_a_decision_value_masked_by_the_output_rails_comes_from_the_model_answer():
    # GLiNER reads "rembourser" as a name; the texts stay the masked ones
    raw = '```json\n{"recommendation": "rembourser", "confidence": 0.85, "reasoning": "Colis perdu, Jean Dupont.", "review": null}\n```'
    shown = '```json\n{"recommendation": "[PERSON]", "confidence": 0.85, "reasoning": "Colis perdu, [PERSON].", "review": null}\n```'
    decision = parse_masked_decision(shown, raw, POSTAL)
    assert decision["recommendation"] == "rembourser" and decision["confidence"] == 0.85
    assert decision["reasoning"] == "Colis perdu, [PERSON]."


def test_a_valid_masked_decision_is_kept_and_an_invalid_one_stays_invalid():
    shown = '```json\n{"recommendation": "rejeter", "confidence": 0.7}\n```'
    assert parse_masked_decision(shown, shown.replace("rejeter", "rembourser"), POSTAL)["recommendation"] == "rejeter"
    # neither answer has a decision value: the backend hands the case to a reviewer
    invented = '```json\n{"recommendation": "indemniser", "confidence": 0.7}\n```'
    assert parse_masked_decision(invented, invented, POSTAL)["recommendation"] == "indemniser"
    assert parse_masked_decision("No block.", "", POSTAL)["recommendation"] is None
