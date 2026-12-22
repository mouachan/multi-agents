"""The text handling of the server (no model needed):
    podman run --rm -v ./guardrails/gliner-server:/src:ro,Z -w /src registry.access.redhat.com/ubi9/python-312 \
      bash -c "pip install -q fastapi pytest && python -m pytest -q -p no:cacheprovider test_server.py"
"""
import pytest

import server
from server import PRONOUNS, chunks, ignored_words, is_name, tagged, without_overlaps

TEXT = "Le sinistre de Jean Martin a été déclaré à Lyon. " * 20


def test_chunks_cover_the_text_and_overlap():
    pieces = list(chunks(TEXT, 120, 40))
    assert pieces[0][0] == 0 and pieces[-1][0] + len(pieces[-1][1]) == len(TEXT)
    for (offset, chunk), (next_offset, _) in zip(pieces, pieces[1:]):
        assert TEXT[offset:offset + len(chunk)] == chunk and next_offset < offset + len(chunk)


def test_a_name_seen_twice_is_kept_once_and_every_occurrence_stays():
    jean = {"suggested_label": "person", "value": "Jean Martin"}
    found = [{**jean, "start_position": 15, "end_position": 26, "score": 0.9},
             {**jean, "start_position": 15, "end_position": 26, "score": 0.8},     # the next chunk saw it too
             {**jean, "start_position": 64, "end_position": 75, "score": 0.7}]     # a second occurrence
    kept = without_overlaps(found)
    assert [(e["start_position"], e["score"]) for e in kept] == [(15, 0.9), (64, 0.7)]


def test_tagged_text():
    entity = {"suggested_label": "person", "start_position": 15, "end_position": 26}
    assert tagged("Le sinistre de Jean Martin.", [entity]) == "Le sinistre de [Jean Martin](person)."


def test_pronouns_are_not_names():
    assert {"je", "vous", "i", "we"} <= PRONOUNS and "marie" not in PRONOUNS


@pytest.mark.parametrize("value", ["le client", "Le client", "the insured", "a person", "customer", "CLIENT",
                                   "The Customer", "l'assuré", "l’assurée", "notre conducteur", "rembourser",
                                   "Maître d'ouvrage", "Maître d’ouvrage", "Acheteur", "Contracting Authority",
                                   "le maître d'œuvre",
                                   "Rembourser", "réexpédier", "le demandeur", "jean martin", "Je"])
def test_roles_common_words_and_lowercase_spans_are_not_names(value):
    assert not is_name(value, "person")


@pytest.mark.parametrize("value", ["Jean Martin", "M. Dupont", "Marie", "le Dr Martin", "MARTIN", "l'Hermitte",
                                   "Jean-Pierre", "Mme Durand-Leroy"])
def test_names_are_kept(value):
    assert is_name(value, "person")


def test_other_labels_need_no_capital():
    assert is_name("jean.martin@mail.fr", "email") and not is_name("customer", "email")


def test_ignored_words_are_a_comma_separated_list_in_any_case():
    assert ignored_words(" Client, ASSURÉ ,,customer ") == {"client", "assuré", "customer"}


def test_extract_masks_only_the_names(monkeypatch):
    text = "Le client Jean Martin demande à rembourser l'assuré."
    spans = [("Le client", 0.9), ("Jean Martin", 0.95), ("rembourser", 0.6), ("l'assuré", 0.7)]

    class Model:     # what GLiNER returns for one chunk, without loading it
        def inference(self, chunks, labels, threshold, flat_ner):
            return [[{"text": value, "label": "person", "score": score, "start": text.index(value),
                      "end": text.index(value) + len(value)} for value, score in spans]]
    monkeypatch.setattr(server, "model", Model())
    result = server.extract(server.ExtractRequest(text=text))
    assert [e["value"] for e in result["entities"]] == ["Jean Martin"]
    assert result["tagged_text"] == "Le client [Jean Martin](person) demande à rembourser l'assuré."


@pytest.mark.parametrize("value", ["Arrhenius", "Navier-Stokes", "l'équation de Navier-Stokes"[15:], "Hartree-Fock"])
def test_laws_named_after_scientists_are_not_names(value):
    assert not is_name(value, "person")


def test_extractions_are_counted_under_the_dashboard_metric_names(monkeypatch):
    from prometheus_client import generate_latest

    class Model:
        def inference(self, chunks, labels, threshold, flat_ner):
            return [[] for _ in chunks]
    monkeypatch.setattr(server, "model", Model())
    server.extract(server.ExtractRequest(text="Bonjour"))
    metrics = generate_latest().decode()
    assert 'kserve_vllm:request_success_total{finished_reason="stop",model_name="gliner"}' in metrics
    assert 'kserve_vllm:e2e_request_latency_seconds_count{model_name="gliner"}' in metrics
    assert 'kserve_vllm:num_requests_running{model_name="gliner"} 0.0' in metrics


def test_series_are_declared_before_any_request():
    from prometheus_client import generate_latest
    server.declare_series("idle-model")
    metrics = generate_latest().decode()
    assert 'kserve_vllm:num_requests_running{model_name="idle-model"} 0.0' in metrics
    assert 'kserve_vllm:request_success_total{finished_reason="error",model_name="idle-model"} 0.0' in metrics
