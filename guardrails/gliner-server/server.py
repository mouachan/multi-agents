"""Finds people's names (and other personal data) in six languages, for NeMo Guardrails.

NeMo's built-in detector (Presidio) runs an English model: it misses French names and takes French
words for names. This server runs GLiNER (urchade/gliner_multi_pii-v1: en, fr, de, es, it, pt) for the
rails "gliner mask pii on input / output" (helm/multi-agents/templates/guardrails/nemo-configmap.yaml),
with the API that nemoguardrails/library/gliner expects:

    POST /v1/extract  {"text", "labels"?, "threshold", "chunk_length", "overlap", "flat_ner"}
                   -> {"entities": [{"value", "suggested_label", "start_position", "end_position", "score"}],
                       "total_entities", "tagged_text"}
    GET  /health      503 until the model is loaded
    GET  /metrics     Prometheus metrics, under the names the Models dashboard of OpenShift AI reads (kserve_vllm:*)
                      (requests running, waiting and finished, end-to-end latency; label model_name, the
                      --served-model-name KServe passes): the token panels stay empty, this is no LLM

NeMo replaces each entity by its label in capitals: "person" -> [PERSON]. The text is read in
overlapping chunks of CHUNK_CHARS characters, all in one batch (the model reads up to 384 words; NeMo's
default chunk_length, 384 characters, would cut a page in a dozen pieces); every occurrence of a name
is returned, and of two overlapping spans the best scored is kept.

The model also takes roles and common words for people ("le client", "the insured", "a person", even
the verb "rembourser"): such spans are dropped (is_name).
"""
import argparse
import logging
import os
import re
import threading
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional, Set

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from prometheus_client import Counter, Gauge, Histogram, make_asgi_app
from pydantic import BaseModel

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger("gliner-server")

MODEL_NAME = os.getenv("MODEL_NAME", "urchade/gliner_multi_pii-v1")
DEFAULT_LABELS = os.getenv("DEFAULT_LABELS", "person").split(",")
CHUNK_CHARS = int(os.getenv("CHUNK_CHARS", "1500"))   # ~250 words, under the model's 384
# The model sometimes takes a personal pronoun for a person ("Je peux vous aider" -> "Je": 0.86)
PRONOUNS = {"je", "j", "tu", "il", "elle", "on", "nous", "vous", "ils", "elles", "moi", "toi", "lui", "eux",
            "i", "you", "he", "she", "we", "they", "me", "him", "her", "us", "them"}
# ...and a role or a word of the business for a person: never masked, with or without their article.
# IGNORED_WORDS (comma-separated, any case) replaces this list when it is not empty.
DEFAULT_IGNORED_WORDS = (
    "client,clients,cliente,clientes,customer,customers,insured,assuré,assurée,assurés,assurées,assure,assuree,"
    "person,persons,people,personne,personnes,claimant,claimants,demandeur,demandeuse,demandeurs,"
    "bénéficiaire,bénéficiaires,beneficiaire,beneficiary,policyholder,policyholders,souscripteur,souscriptrice,"
    "sinistré,sinistrée,sinistrés,conducteur,conductrice,driver,tiers,expert,experts,reviewer,reviewers,"
    "user,users,utilisateur,utilisatrice,utilisateurs,rembourser,réexpédier,reexpedier,rejeter,escalader,"
    # roles of a public tender (the tender data has a "maitre_ouvrage" field), written with a capital
    "maître d'ouvrage,maître d’ouvrage,maitre d'ouvrage,maitre d’ouvrage,maître d ouvrage,maitre d ouvrage,"
    "maître d'œuvre,maître d’œuvre,maitre d'oeuvre,maître d œuvre,maitre d oeuvre,acheteur,acheteuse,acheteurs,"
    "buyer,buyers,pouvoir adjudicateur,contracting authority,titulaire,soumissionnaire,soumissionnaires,"
    # laws, equations and methods named after scientists (the science agent's questions)
    "navier-stokes,navier stokes,reynolds,arrhenius,eyring,schrödinger,schrodinger,hartree-fock,"
    "born-oppenheimer,kohn-sham,boltzmann,maxwell-boltzmann,planck,avogadro,coulomb,lennard-jones,"
    "michaelis-menten,hückel,huckel,hammond,marcus,fourier,laplace,euler,lagrange,newton,stokes,"
    "nusselt,prandtl,fick,henry,raoult,hess,gibbs,helmholtz,debye-hückel,debye,pauli,heisenberg")
# Articles and determiners before a role: "le client", "l'assuré", "the insured", "votre conseiller"
DETERMINERS = {"le", "la", "l", "les", "un", "une", "du", "de", "des", "the", "a", "an", "this", "that",
               "ce", "cet", "cette", "mon", "ma", "mes", "notre", "votre", "leur"}
WORD = re.compile(r"[^\s'’]+")    # an elided article is a word of its own: "l'assuré" -> "l", "assuré"
NAME_LABELS = {"person"}          # written with a capital (an e-mail address or a number is not)


def ignored_words(value: str) -> Set[str]:
    """The words of a comma-separated list, lowercased."""
    return {word.strip().lower() for word in value.split(",") if word.strip()}


IGNORED_WORDS = ignored_words(os.getenv("IGNORED_WORDS") or DEFAULT_IGNORED_WORDS)

model = None
SERVED_MODEL_NAME = os.getenv("SERVED_MODEL_NAME", "gliner")
# One extraction at a time: PyTorch already uses every CPU of the pod (OMP_NUM_THREADS), two at
# once would only throttle each other; the others wait (kserve_vllm:num_requests_waiting)
_inference = threading.Lock()
RUNNING = Gauge("kserve_vllm:num_requests_running", "Extractions running", ["model_name"])
WAITING = Gauge("kserve_vllm:num_requests_waiting", "Extractions waiting for the model", ["model_name"])
FINISHED = Counter("kserve_vllm:request_success", "Extractions finished", ["model_name", "finished_reason"])
LATENCY = Histogram("kserve_vllm:e2e_request_latency_seconds", "Extraction time, waiting included", ["model_name"],
                    buckets=(0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0))


def declare_series(model_name: str) -> None:
    """Every series at zero from the start: a replica without traffic still counts in the dashboard."""
    RUNNING.labels(model_name).set(0)
    WAITING.labels(model_name).set(0)
    for reason in ("stop", "error"):
        FINISHED.labels(model_name, reason)
    LATENCY.labels(model_name)


class ExtractRequest(BaseModel):
    text: str
    labels: Optional[List[str]] = None
    threshold: float = 0.5
    chunk_length: int = 384       # characters per chunk (at least CHUNK_CHARS are read)
    overlap: int = 128            # characters shared by two consecutive chunks
    flat_ner: bool = True


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global model
    from gliner import GLiNER       # heavy import (torch): only in the running server
    logger.info("Loading %s", MODEL_NAME)
    model = GLiNER.from_pretrained(MODEL_NAME)
    logger.info("Model loaded; default labels: %s", ", ".join(DEFAULT_LABELS))
    yield


app = FastAPI(title="GLiNER PII server", lifespan=lifespan)
app.mount("/metrics", make_asgi_app())


@app.get("/health")
def health():
    if model is None:
        return JSONResponse({"status": "loading", "model": MODEL_NAME}, status_code=503)
    return {"status": "healthy", "model": MODEL_NAME}


@app.post("/v1/extract")
def extract(request: ExtractRequest) -> Dict[str, Any]:
    if model is None:
        raise HTTPException(status_code=503, detail="The model is loading")
    started = time.monotonic()
    WAITING.labels(SERVED_MODEL_NAME).inc()
    with _inference:
        WAITING.labels(SERVED_MODEL_NAME).dec()
        RUNNING.labels(SERVED_MODEL_NAME).inc()
        try:
            result = _extract(request)
            FINISHED.labels(SERVED_MODEL_NAME, "stop").inc()
            return result
        except Exception:
            FINISHED.labels(SERVED_MODEL_NAME, "error").inc()
            raise
        finally:
            RUNNING.labels(SERVED_MODEL_NAME).dec()
            LATENCY.labels(SERVED_MODEL_NAME).observe(time.monotonic() - started)


def _extract(request: ExtractRequest) -> Dict[str, Any]:
    labels = request.labels or DEFAULT_LABELS
    pieces = list(chunks(request.text, max(request.chunk_length, CHUNK_CHARS), request.overlap))
    results = model.inference([chunk for _, chunk in pieces], labels, threshold=request.threshold,
                              flat_ner=request.flat_ner) if pieces else []
    found = [{"value": entity["text"], "suggested_label": entity["label"], "score": float(entity["score"]),
              "start_position": offset + entity["start"], "end_position": offset + entity["end"]}
             for (offset, _), chunk_entities in zip(pieces, results) for entity in chunk_entities]
    entities = without_overlaps([e for e in found if is_name(e["value"], e["suggested_label"])])
    return {"entities": entities, "total_entities": len(entities), "tagged_text": tagged(request.text, entities)}


def is_name(value: str, label: str) -> bool:
    """Whether a span the model found may be what it says: not a pronoun, nor an ignored word (with or
    without its determiners), and for a name at least one word with a capital ("Jean Martin", "M. Dupont",
    not "le client" nor "rembourser")."""
    words = WORD.findall(value)
    while len(words) > 1 and words[0].lower() in DETERMINERS:
        words = words[1:]
    text = value.strip(" '’").lower()
    if text in PRONOUNS or text in IGNORED_WORDS or " ".join(words).lower() in IGNORED_WORDS:
        return False
    return label.lower() not in NAME_LABELS or any(_capitalized(word) for word in words)


def _capitalized(word: str) -> bool:
    """The first letter of the word is a capital ("(Jean" too)."""
    return next((c.isupper() for c in word if c.isalpha()), False)


def chunks(text: str, length: int, overlap: int):
    """(offset, chunk) pairs covering the text; a chunk ends at a space when it can, not in a word."""
    start = 0
    while start < len(text):
        end = min(start + length, len(text))
        if end < len(text) and " " in text[start + overlap:end]:
            end = text.rindex(" ", start + overlap, end)
        yield start, text[start:end]
        if end == len(text):
            return
        start = max(end - overlap, start + 1)


def without_overlaps(entities: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Every entity once: of overlapping spans (two chunks saw the same name), the best scored stays."""
    kept: List[Dict[str, Any]] = []
    for entity in sorted(entities, key=lambda e: -e["score"]):
        if all(entity["end_position"] <= k["start_position"] or entity["start_position"] >= k["end_position"] for k in kept):
            kept.append(entity)
    return sorted(kept, key=lambda e: e["start_position"])


def tagged(text: str, entities: List[Dict[str, Any]]) -> str:
    """The text with each entity written [value](label)."""
    for entity in reversed(entities):
        start, end = entity["start_position"], entity["end_position"]
        text = f"{text[:start]}[{text[start:end]}]({entity['suggested_label']}){text[end:]}"
    return text


if __name__ == "__main__":
    import uvicorn
    parser = argparse.ArgumentParser()
    parser.add_argument("--served-model-name", default=SERVED_MODEL_NAME,
                        help="label model_name of the metrics (KServe: the InferenceService name)")
    SERVED_MODEL_NAME = parser.parse_args().served_model_name
    declare_series(SERVED_MODEL_NAME)
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8080")))
