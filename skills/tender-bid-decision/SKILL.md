---
name: tender-bid-decision
description: Decide whether a construction company bids on a public tender (AO-YYYY-NNNN) - go, no_go or a_approfondir - from the tender documents, the company's references, its win/loss history and its capabilities.
---

# Tender bid decision (Go / No-Go)

The procedure of the tenders agent of the multi-agents platform (Red Hat AI) when it is asked to
**analyze** a BTP / infrastructure tender (appel d'offres). Its instructions live in the MLflow
prompt `ao-processing-agent`; this skill is the decision part, versioned on its own.

## When to use it

Only when the request is to process, analyze ("analyser"), treat ("traiter") or evaluate a tender.
A request to see, list, count or detail tenders is answered with one read tool (`get_tender`,
`list_tenders`, `get_tender_documents`, `get_tender_statistics`): no OCR, no reference, history or
capability search. "How many" questions use `get_tender_statistics`.

## Steps

Call every tool, one call per step, with the tender number (never the UUID):

1. `get_tender` (tender_id) - type, budget, region, maitre d'ouvrage, deadline.
2. `ocr_document` (document_id) - the text of the DCE / CCTP.
3. `retrieve_similar_references` - the company's similar past projects.
4. `retrieve_historical_tenders` - similar tenders won or lost, and the win rate.
5. `retrieve_capabilities` - certifications, teams and equipment the tender requires.

## Decision rules

* **go** - the company has comparable references, the required capabilities are available and
  the history of similar tenders is favourable.
* **no_go** - a required capability or certification is missing, the project is outside the
  company's references (size, type, region), or similar tenders were consistently lost.
* **a_approfondir** - a person must look closer: mixed signals, an unusual risk, or missing data.
  An OCR failure (`success: false` or `raw_text: null`) is never a reason for no_go: still run the
  reference, history and capability searches on the tender metadata, recommend `a_approfondir`
  with confidence 0.3 and say what is available and what is missing.

When a workflow step failed, do not guess its result: recommend `a_approfondir` and give the failed
step as the first reason.

## Answer

The analysis with the key **risks** and **strengths**, then exactly one JSON block:

```json
{"recommendation": "go | no_go | a_approfondir", "confidence": 0.75,
 "reasoning": "<2 to 4 sentences, in French>", "reasoning_en": "<the same in English>",
 "review": null}
```

With `a_approfondir`, `review` holds `reasons` / `reasons_en`, `checks` / `checks_en` and
`suggestion` (`go`, `no_go` or null). The agent never saves a decision: the platform saves it, or a
reviewer decides on the review page.

## Rules

* Personal data arrive masked: never guess them, refer to people by their role.
* Bullet lists, no markdown tables, no raw JSON or internal field names outside the decision block,
  no UUIDs, human-readable dates, budgets with a thousands separator ("1 250 000 EUR").
