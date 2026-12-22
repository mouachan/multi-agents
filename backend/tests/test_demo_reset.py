"""Demo reset (app/services/demo_reset.py): the cases are back to their installation state, and the
science agent forgets its lessons and sessions."""
from sqlalchemy import text

from app.core.database import AsyncSessionLocal
from conftest import API, first_case, wait_for_jobs


async def test_reset_brings_processed_cases_back(client, agent, fresh_data):
    claim = await first_case(client, "claims")
    agent.answer.update(decision={"recommendation": "approve", "confidence": 0.9})
    await client.post(f"{API}/claims/{claim['id']}/process")
    await wait_for_jobs()
    assert (await client.get(f"{API}/claims/{claim['id']}")).json()["status"] == "completed"

    result = (await client.post(f"{API}/admin/reset")).json()
    assert result["loaded"]["claims"] > 0

    reloaded = next(c for c in (await client.get(f"{API}/claims/")).json()["items"] if c["number"] == claim["number"])
    assert reloaded["status"] == "pending"


async def test_overview_counts_every_domain(client):
    overview = (await client.get(f"{API}/admin/overview")).json()
    assert {d["domain"] for d in overview["domains"]} == {"claims", "tenders", "postal"}
    assert "knowledge_base" in overview["references"]


async def scalar(sql: str):
    async with AsyncSessionLocal() as db:
        return (await db.execute(text(sql))).scalar()


async def test_reset_forgets_the_science_agents_lessons_and_sessions(client):
    # The session tables as LangGraph's setup() creates them (an installation job, not init.sql)
    async with AsyncSessionLocal() as db:
        await db.execute(text("INSERT INTO science_lessons (title, lesson, status) VALUES ('t', 'l', 'validated')"))
        await db.execute(text("CREATE SCHEMA science_sessions"))
        await db.execute(text("CREATE TABLE science_sessions.checkpoints (thread_id TEXT)"))
        await db.execute(text("CREATE TABLE science_sessions.checkpoint_migrations (v INTEGER)"))
        await db.execute(text("INSERT INTO science_sessions.checkpoints VALUES ('session_x')"))
        await db.execute(text("INSERT INTO science_sessions.checkpoint_migrations VALUES (1)"))
        await db.commit()
    try:
        result = (await client.post(f"{API}/admin/reset")).json()
        assert result["forgotten"]["science_lessons"] >= 1 and result["forgotten"]["science_session_tables"] == 1
        assert await scalar("SELECT COUNT(*) FROM science_lessons") == 0
        assert await scalar("SELECT COUNT(*) FROM science_sessions.checkpoints") == 0
        assert await scalar("SELECT COUNT(*) FROM science_sessions.checkpoint_migrations") == 1   # schema version
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(text("DROP SCHEMA science_sessions CASCADE"))
            await db.commit()


async def test_reset_works_without_the_science_agents_sessions(client):
    assert await scalar("SELECT to_regnamespace('science_sessions') IS NULL")   # the agent was never installed
    result = (await client.post(f"{API}/admin/reset")).json()
    assert result["forgotten"]["science_session_tables"] == 0
