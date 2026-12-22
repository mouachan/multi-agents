"""Lessons of the science agent (app/api/lessons.py): a person validates or rejects what the agent proposed.

The lessons are written as the MCP server "memory" writes them (status "proposed"); the access rule (the
science agent) is checked in test_access.py.
"""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.lesson import ScienceLesson
from conftest import API

TRACE_ID = "tr-" + "0123456789abcdef" * 2


@pytest.fixture
async def lessons():
    """Two proposed lessons, the second one newer; removed after the test."""
    now = datetime.now(timezone.utc)
    rows = [
        ScienceLesson(title="NEB needs convergence", lesson="Check `converged` before giving a barrier.",
                      evidence="NEB HCN->HNC: 13.3 kcal/mol, converged=false", proposed_by="demo-research",
                      session_id="session_a", created_at=now - timedelta(minutes=5)),
        ScienceLesson(title="Scan for isomerizations", lesson="Use method=scan for HCN->HNC.",
                      evidence="scan: 45.6 kcal/mol (published 44.5-48.2)", proposed_by="demo-research",
                      session_id="session_b", created_at=now),
    ]
    async with AsyncSessionLocal() as db:
        db.add_all(rows)
        await db.commit()
    yield [str(row.id) for row in rows]
    async with AsyncSessionLocal() as db:
        await db.execute(delete(ScienceLesson).where(ScienceLesson.id.in_([row.id for row in rows])))
        await db.commit()


async def test_lessons_are_listed_the_newest_first(client, lessons):
    listed = (await client.get(f"{API}/lessons")).json()
    ours = [lesson for lesson in listed if lesson["id"] in lessons]
    assert [lesson["id"] for lesson in ours] == [lessons[1], lessons[0]]
    assert ours[0] == {**ours[0], "title": "Scan for isomerizations", "status": "proposed",
                       "proposed_by": "demo-research", "session_id": "session_b", "decided_by": None,
                       "decided_at": None, "decision_reason": None}
    assert set(ours[0]) == {"id", "title", "lesson", "evidence", "status", "proposed_by", "session_id",
                            "created_at", "decided_by", "decided_at", "decision_reason"}


async def test_a_validation_keeps_who_when_and_why(client, lessons):
    response = await client.post(f"{API}/lessons/{lessons[1]}/validate", json={"reason": "Matches the reference"})
    assert response.status_code == 200
    validated = response.json()
    assert validated["status"] == "validated" and validated["decided_by"] == "local-admin"
    assert validated["decision_reason"] == "Matches the reference" and validated["decided_at"]

    by_status = {status: {lesson["id"] for lesson in (await client.get(f"{API}/lessons", params={"status": status})).json()}
                 for status in ("proposed", "validated")}
    assert lessons[1] in by_status["validated"] and lessons[1] not in by_status["proposed"]
    assert lessons[0] in by_status["proposed"]


async def test_a_lesson_can_be_rejected_without_a_body(client, lessons):
    rejected = (await client.post(f"{API}/lessons/{lessons[0]}/reject")).json()
    assert rejected["status"] == "rejected" and rejected["decision_reason"] is None


async def test_a_decision_is_final(client, lessons):
    await client.post(f"{API}/lessons/{lessons[0]}/reject", json={"reason": "Too broad"})
    again = await client.post(f"{API}/lessons/{lessons[0]}/validate", json={})
    assert again.status_code == 409 and "already rejected by local-admin" in again.json()["detail"]
    listed = next(lesson for lesson in (await client.get(f"{API}/lessons")).json() if lesson["id"] == lessons[0])
    assert listed["status"] == "rejected" and listed["decision_reason"] == "Too broad"


async def test_a_validated_lesson_can_be_withdrawn_but_not_validated_again(client, lessons):
    await client.post(f"{API}/lessons/{lessons[1]}/validate", json={})
    withdrawn = await client.post(f"{API}/lessons/{lessons[1]}/reject", json={"reason": "Wrong for other isomerizations"})
    assert withdrawn.status_code == 200 and withdrawn.json()["status"] == "rejected"
    again = await client.post(f"{API}/lessons/{lessons[1]}/validate", json={})
    assert again.status_code == 409


async def test_unknown_lesson(client):
    response = await client.post(f"{API}/lessons/00000000-0000-0000-0000-000000000000/validate", json={})
    assert response.status_code == 404


async def test_unknown_status(client):
    assert (await client.get(f"{API}/lessons", params={"status": "approved"})).status_code == 422


async def test_the_decision_is_recorded_on_the_mlflow_trace(client, lessons, monkeypatch):
    feedback = []

    async def log_feedback(trace_id, name, value, source, rationale=None):
        feedback.append((trace_id, name, value, source, rationale))
    monkeypatch.setattr("app.services.lessons.tracing.log_feedback", log_feedback)

    await client.post(f"{API}/lessons/{lessons[1]}/validate", json={"reason": "Matches the reference",
                                                                     "trace_id": TRACE_ID})
    assert feedback == [(TRACE_ID, "lesson_decision", "validated", "local-admin",
                         'Lesson "Scan for isomerizations": Matches the reference')]


async def test_only_an_mlflow_trace_id_is_accepted(client, lessons):
    response = await client.post(f"{API}/lessons/{lessons[1]}/validate", json={"trace_id": "../experiments/1"})
    assert response.status_code == 422


async def test_mlflow_down_does_not_fail_the_decision(client, lessons, monkeypatch):
    monkeypatch.setattr(settings, "mlflow_tracking_uri", "http://127.0.0.1:9")   # nothing listens there
    response = await client.post(f"{API}/lessons/{lessons[1]}/validate", json={"trace_id": TRACE_ID})
    assert response.status_code == 200 and response.json()["status"] == "validated"
