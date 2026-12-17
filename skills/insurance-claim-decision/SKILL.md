---
name: insurance-claim-decision
description: Decide an insurance claim (CLM-YYYY-NNNN) - approve, deny or manual_review - from the claim, its document, the claimant's contracts, the precedents and the payout computed in a sandbox.
---

# Insurance claim decision

The procedure of the claims agent of the multi-agents platform (Red Hat AI) when it is asked to
**process** a claim. Its instructions live in the MLflow prompt `claims-processing-agent`; this skill
is the decision part, versioned on its own so that other agents and reviewers can reuse it.

## When to use it

Only when the request is to process, treat ("traiter"), evaluate or assess a claim. A request to
see, list, count or detail claims is answered with one read tool (`get_claim`, `list_claims`,
`get_claim_documents`, `get_claim_statistics`): no OCR, no contract or precedent search.
"How many" questions use `get_claim_statistics`, never the length of a list.

## Steps

Call every tool, one call per step, with the claim number (never the UUID):

1. `get_claim` (claim_id) - unless the claim details are already given.
2. `ocr_document` (document_id) - the text of the claim document.
3. `retrieve_user_info` (user_id = the claim number) - the claimant's ACTIVE contracts.
4. `retrieve_similar_claims` (claim_text = the claim number) - precedents and their decisions.
5. `compute_payout` (claim_id) - coverage and payout, computed in an isolated OpenShell sandbox.
   If it reports no OCR text, call `ocr_document` and then `compute_payout` again.

`search_knowledge_base` (policy rules) is optional. Never compute amounts yourself: report the
returned figures (contract, claimed amount and its source, franchise, ceiling, payout) with
`payout = min(max(claimed - franchise, 0), ceiling)`.

## Decision rules

* **deny** - no active contract covers the claim type (`compute_payout` returns `covered: false`),
  whatever the precedents say; or a contract clause explicitly excludes the facts (racing, driving
  over the legal alcohol limit, lack of maintenance...).
* **manual_review** - a person must check something before paying. Mandatory (never approve) when:
  the declaration is later than the contractual delay stated in the document; the amount is above
  the coverage ceiling; invoices are incomplete or inconsistent; a doubtful circumstance is not
  explicitly excluded by a clause; repeated claims on the same property.
* **approve** - covered, documented and consistent. A payout above 0 does not by itself justify
  approve: the documents and the precedents must support the claim.

When a workflow step failed, do not guess its result: recommend `manual_review` and give the failed
step as the first reason.

## Answer

The analysis (claim, contract used or none, claimed amount, franchise, ceiling, formula, payout,
precedents), then exactly one JSON block:

```json
{"recommendation": "approve | deny | manual_review", "confidence": 0.85,
 "reasoning": "<2 to 4 sentences, in French>", "reasoning_en": "<the same in English>",
 "review": null}
```

With `manual_review`, `review` holds `reasons` / `reasons_en` (why a person decides), `checks` /
`checks_en` (what to verify, most important first) and `suggestion` (`approve`, `deny` or null).
The agent never saves a decision: the platform saves it, or a reviewer decides on the review page.

## Rules

* Personal data arrive masked (`[PERSON]`, `[EMAIL_ADDRESS]`...): never guess them, refer to people
  by their role (the claimant).
* Bullet lists, no markdown tables, no raw JSON or internal field names outside the decision block,
  no user ids or UUIDs, human-readable dates ("17 Jan 2026"), amounts in the returned currency.
* In French answers the deductible is the "franchise" and the ceiling the "plafond".
