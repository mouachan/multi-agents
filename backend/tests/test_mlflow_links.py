"""The links to the MLflow UI (app/core/tracing.py): the UI of OpenShift AI reads the workspace before the "#"."""
from app.core import tracing
from app.core.config import settings
from app.services import cases

TRACE = ("https://rh-ai.example.com/mlflow/?workspace=multi-agents"
         "#/experiments/3/traces?selectedEvaluationId=tr-abc&startTimeLabel=ALL")


def test_a_trace_link_opens_the_workspace_and_the_trace(monkeypatch):
    monkeypatch.setattr(settings, "mlflow_ui_url", "https://rh-ai.example.com/mlflow/")
    monkeypatch.setattr(settings, "mlflow_rhoai_workspace", "multi-agents")
    monkeypatch.setattr(tracing, "_experiment_id", "3")
    assert tracing.trace_link("tr-abc") == TRACE
    assert tracing.mlflow_ui_link("/experiments/3/runs/r1") == (
        "https://rh-ai.example.com/mlflow/?workspace=multi-agents#/experiments/3/runs/r1")

    # a case processed before keeps its trace id: its link is built anew
    assert cases.trace({"mlflow_trace_id": "tr-abc", "mlflow_url": "https://old/#/x"})["mlflow_url"] == TRACE
    # tracing off (no experiment): the saved link
    monkeypatch.setattr(tracing, "_experiment_id", None)
    assert cases.trace({"mlflow_trace_id": "tr-abc", "mlflow_url": "https://old"})["mlflow_url"] == "https://old"
    assert cases.trace(None) is None


def test_without_workspace_or_ui_url(monkeypatch):
    monkeypatch.setattr(settings, "mlflow_rhoai_workspace", "")
    monkeypatch.setattr(settings, "mlflow_ui_url", "http://localhost:5000")
    assert tracing.mlflow_ui_link("/experiments/1") == "http://localhost:5000/#/experiments/1"
    monkeypatch.setattr(settings, "mlflow_ui_url", "")
    assert tracing.mlflow_ui_link("/experiments/1") is None
