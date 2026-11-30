"""The case tools of the three domains (shared/cases.py): claims, tenders and postal complaints."""
import pytest

from conftest import CLAIMANT, call
from shared.db import fetch_one

DOMAINS = [
    # server, list tool, get tool, its argument, documents tool, statistics tool, case key, a seeded case
    ("claims", "list_claims", "get_claim", "claim_id", "get_claim_documents", "get_claim_statistics", "claim",
     "SELECT claim_number AS number FROM claims ORDER BY claim_number LIMIT 1"),
    ("tenders", "list_tenders", "get_tender", "tender_id", "get_tender_documents", "get_tender_statistics", "tender",
     "SELECT tender_number AS number FROM tenders ORDER BY tender_number LIMIT 1"),
    ("postal", "list_reclamations", "get_reclamation", "reclamation_id", "get_reclamation_documents",
     "get_reclamation_statistics", "reclamation",
     "SELECT reclamation_number AS number FROM reclamations ORDER BY reclamation_number LIMIT 1"),
]


@pytest.mark.parametrize("server, list_tool, get_tool, argument, documents_tool, statistics_tool, key, seeded", DOMAINS)
async def test_list_read_documents_statistics(servers, server, list_tool, get_tool, argument, documents_tool,
                                              statistics_tool, key, seeded):
    mcp = servers[server]
    number = (await fetch_one(seeded))["number"]

    listing = await call(mcp, list_tool, limit=5)
    assert listing["success"] and 0 < listing["listed"] == len(listing[f"{key}s"]) <= 5 <= listing["matching"]
    assert "processing_time_seconds" in listing

    case = await call(mcp, get_tool, **{argument: number})
    assert case["success"] and case[key]["number"] == number
    assert "decision" in case and "document_path" not in case[key]

    documents = await call(mcp, documents_tool, **{argument: number})
    assert documents["success"] and documents["number"] == number

    statistics = await call(mcp, statistics_tool)
    assert statistics["success"] and sum(statistics["by_status"].values()) == statistics["total"] > 0


async def test_an_unknown_case_is_refused(servers):
    result = await call(servers["claims"], "get_claim", claim_id="CLM-1999-9999")
    assert result == {**result, "success": False, "error": "Claim CLM-1999-9999 not found"}


async def test_a_status_filter_lists_only_that_status(servers):
    listing = await call(servers["claims"], "list_claims", status="pending", limit=3)
    assert {c["status"] for c in listing["claims"]} == {"pending"} and listing["listed"] == 3
    pending = await fetch_one("SELECT COUNT(*) AS n FROM claims WHERE status = 'pending' AND NOT is_archived")
    assert listing["matching"] == pending["n"] > 3    # how many match, not how many are listed


async def test_the_complaint_comes_with_its_tracking_events(servers):
    number = (await fetch_one("""SELECT r.reclamation_number AS number FROM reclamations r
        WHERE EXISTS (SELECT 1 FROM tracking_events t WHERE t.numero_suivi = r.numero_suivi) LIMIT 1"""))["number"]
    complaint = await call(servers["postal"], "get_reclamation", reclamation_id=number)
    assert complaint["tracking_events"] and complaint["tracking_events"][0]["event_type"]


async def test_tracking_timeline(servers):
    parcel = (await fetch_one("SELECT numero_suivi FROM tracking_events LIMIT 1"))["numero_suivi"]
    tracking = await call(servers["tracking"], "get_tracking", numero_suivi=parcel)
    assert tracking["success"] and tracking["total_events"] == len(tracking["events"]) > 0
    assert tracking["last_event"] == tracking["events"][-1] and isinstance(tracking["is_delivered"], bool)


async def test_payout_figures_are_returned_without_the_sandbox(servers, auto_claims):
    # no sandbox in the tests: the figures are still returned, with the error
    number, _ = auto_claims
    payout = await call(servers["claims"], "compute_payout", claim_id=number)
    assert payout["success"] is False and "sandbox" in payout["error"]
    assert payout["claim_number"] == number and payout["covered"] is True
    assert payout["contract"]["type"] == "Auto Insurance" and payout["contract"]["coverage_amount"] > 0
    assert payout["claimed_amount"] == 6200.0 and payout["currency"] == "EUR"
    assert payout["claimed_source"] == "Montant réclamé (claim document)"
    assert "payout = min(max(claimed - deductible, 0), ceiling)" in payout["code"]
    assert "reason" not in payout and "claimant_contracts" not in payout


async def test_a_claim_without_a_contract_of_its_type_is_not_covered(servers, claimant_without_cover):
    life, _ = claimant_without_cover
    payout = await call(servers["claims"], "compute_payout", claim_id=life)
    assert payout["claim_number"] == life and payout["covered"] is False and payout["contract"] is None
    assert payout["reason"] == "no active Life Insurance contract for the claimant"
    # the claimant's contracts only, never another person's (a precedent's contract, the docstring's example)
    assert payout["claimant_contracts"] == [{"number": "CNT-2099-0001", "type": "Health Insurance", "active": True},
                                            {"number": "CNT-2099-0002", "type": "Auto Insurance", "active": False}]
    assert "covered = False" in payout["code"] and "contract = 'NONE'" in payout["code"]


async def test_an_inactive_contract_does_not_cover(servers, claimant_without_cover):
    _, auto = claimant_without_cover
    payout = await call(servers["claims"], "compute_payout", claim_id=auto)
    assert payout["covered"] is False and payout["reason"] == "no active Auto Insurance contract for the claimant"
    payout = await call(servers["claims"], "compute_payout", claim_id=auto, contract_number="CNT-2099-0002")
    assert payout["covered"] is False and payout["reason"] == "CNT-2099-0002 is not active"


async def test_a_contract_of_another_person_does_not_cover(servers, claimant_without_cover):
    _, auto = claimant_without_cover
    other = (await fetch_one("""SELECT contract_number FROM user_contracts WHERE user_id <> :claimant
        AND is_active AND contract_type = 'Auto Insurance' ORDER BY contract_number LIMIT 1""",
        claimant=CLAIMANT))["contract_number"]
    payout = await call(servers["claims"], "compute_payout", claim_id=auto, contract_number=other)
    assert payout["claim_number"] == auto and payout["covered"] is False and payout["contract"] is None
    assert payout["reason"] == f"{other} is not a contract of the claimant"
    assert other not in {c["number"] for c in payout["claimant_contracts"]} and other not in payout["code"]


async def test_a_contract_of_another_type_does_not_cover(servers, claimant_without_cover):
    life, _ = claimant_without_cover
    payout = await call(servers["claims"], "compute_payout", claim_id=life, contract_number="CNT-2099-0001")
    assert payout["covered"] is False
    assert payout["reason"] == "CNT-2099-0001 is a Health Insurance contract, not Life Insurance (Life claim)"


async def test_without_ocr_text_the_claim_number_is_returned(servers):
    number = (await fetch_one("""SELECT claim_number FROM claims c WHERE NOT EXISTS (SELECT 1 FROM claim_documents d
        WHERE d.claim_id = c.id AND COALESCE(d.raw_ocr_text, '') <> '') ORDER BY claim_number LIMIT 1"""))["claim_number"]
    payout = await call(servers["claims"], "compute_payout", claim_id=number)
    assert payout["success"] is False and payout["claim_number"] == number and "ocr_document" in payout["error"]


async def test_the_claimants_own_contract_covers(servers, auto_claims):
    number, _ = auto_claims
    own = (await fetch_one("""SELECT u.contract_number FROM claims c JOIN user_contracts u ON u.user_id = c.user_id
        WHERE c.claim_number = :number AND u.is_active AND u.contract_type = 'Auto Insurance' LIMIT 1""",
        number=number))["contract_number"]
    payout = await call(servers["claims"], "compute_payout", claim_id=number, contract_number=own.lower())
    assert payout["claim_number"] == number and payout["covered"] is True and payout["contract"]["number"] == own


async def test_the_claimant_is_the_one_of_the_claim(servers, claimant_without_cover):
    life, _ = claimant_without_cover
    by_claim = await call(servers["rag"], "retrieve_user_info", user_id=life)
    assert by_claim["success"] and by_claim["user_id"] == CLAIMANT and by_claim["claim_number"] == life
    assert [c["contract_number"] for c in by_claim["contracts"]] == ["CNT-2099-0001"]     # active ones only
    by_user = await call(servers["rag"], "retrieve_user_info", user_id=CLAIMANT)
    assert by_user["user_id"] == CLAIMANT and "claim_number" not in by_user


@pytest.mark.parametrize("line, expected", [
    ("Montant réclamé : 12 600,00 €", (12600.0, "EUR")),        # French claim form
    ("Amount Claimed: €12,600.00", (12600.0, "EUR")),           # its English translation
    ("Montant reclame: 140 000,00 EUR", (140000.0, "EUR")),     # OCR without accents
    ("Amount Claimed: $1,650.50", (1650.5, "USD")),
    ("Montant réclamé : 720 €", (720.0, "EUR")),
    ("Montant réclamé : 6 400.00 €", (6400.0, "EUR")),
])
def test_the_amount_claimed_is_read_in_both_languages(servers, line, expected):
    amount, currency, _ = servers["claims"]._claimed_amount(f"MONTANT\n{line}\nPIÈCES JOINTES")
    assert (amount, currency) == expected
