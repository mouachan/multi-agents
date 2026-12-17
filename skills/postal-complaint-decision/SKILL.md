---
name: postal-complaint-decision
description: Decide a postal or parcel complaint (RECL-YYYY-NNNN) - rembourser, reexpedier, rejeter or escalader - from the complaint, its photos and documents, the tracking history and the precedents.
---

# Postal complaint decision

The procedure of the postal agent of the multi-agents platform (Red Hat AI) when it is asked to
**process** a complaint (réclamation): damaged, lost or undelivered parcel, lost mail, late
delivery, routing error, theft at a pickup point. Its instructions live in the MLflow prompt
`courrier-reclamation-instructions`; this skill is the decision part, versioned on its own.

## When to use it

Only when the request is to process, treat ("traiter"), evaluate or assess a complaint. A request to
see, list, count or detail complaints is answered with one read tool (`get_reclamation`,
`list_reclamations`, `get_reclamation_documents`, `get_reclamation_statistics`): no OCR, no tracking,
no precedent search. "How many" questions use `get_reclamation_statistics`.

## Steps

Call every tool, one call per step, with the complaint number (never the UUID):

1. `get_reclamation` (reclamation_id) - type, declared value, tracking number, claimant.
2. `get_reclamation_documents` (reclamation_id) - the photos and documents.
3. `get_tracking` (numero_suivi = the tracking number from step 1) - delivered or not, last event.
4. `retrieve_similar_reclamations` (reclamation_text = the complaint number) - precedents and
   their decisions.

`search_courrier_knowledge` (refund and compensation rules) is optional.

## Decision values

* **rembourser** (refund) - the loss, damage or delay is established by the tracking and the
  documents, and the precedents of the same type were refunded.
* **reexpedier** (re-ship) - the item can still be delivered or replaced: routing error, wrong
  address on the carrier's side.
* **rejeter** (reject) - the tracking contradicts the complaint (delivered as declared) or the
  complaint is outside the terms of the service.
* **escalader** (a person decides) - contradictory evidence, an amount disputed or above the
  declared value, repeated complaints from the same customer, or missing data.

When a workflow step failed, do not guess its result: recommend `escalader` and give the failed step
as the first reason.

## Answer

The analysis (complaint, what the tracking shows, the documents, the precedents), then exactly one
JSON block:

```json
{"recommendation": "rembourser | reexpedier | rejeter | escalader", "confidence": 0.85,
 "reasoning": "<2 to 4 sentences, in French>", "reasoning_en": "<the same in English>",
 "review": null}
```

With `escalader`, `review` holds `reasons` / `reasons_en`, `checks` / `checks_en` and `suggestion`
(`rembourser`, `reexpedier`, `rejeter` or null). The agent never saves a decision: the platform saves
it, or a reviewer decides on the review page.

## Rules

* Answer in the language of the user.
* Personal data arrive masked: never guess them, refer to people by their role (the customer).
* Bullet lists, no markdown tables, no raw JSON or internal field names outside the decision block,
  no UUIDs, human-readable dates ("17 Jan 2026").
