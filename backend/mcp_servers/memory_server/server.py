"""MCP server of the long-term memory of the science agent: lessons learnt from its mistakes.

A lesson outlives the agent's sandbox: it is stored in PostgreSQL (table science_lessons), reached
only through this server behind the MCP Gateway (rights per user, guardrails, traces), so another
agent, of any framework, can read it too. Two tools, no generic SQL:
  - propose_lesson writes a lesson with status "proposed": nothing here can validate it. A person
    validates or rejects it in the chat (backend /api/v1/lessons), which records the decision on the
    MLflow trace.
  - search_lessons reads only "validated" lessons, closest to the query first (pgvector, the same
    nomic embeddings and task prefixes as the other servers).
A lesson is text the agent will read again: instructions hidden in it are removed and personal data
masked when it is written, so the stored text is clean.
"""
import os
from typing import Any, Dict

from shared.db import fetch_all, insert_returning
from shared.injection import clean_text
from shared.ogx import as_vector, embed
from shared.personal_data import mask
from shared.server import create_mcp, serve
from shared.tools import ToolError, required, tool

mcp = create_mcp("memory-server")

AGENT = os.getenv("LESSON_AUTHOR", "science-agent")
MIN_SIMILARITY = float(os.getenv("LESSON_MIN_SIMILARITY", "0.5"))
LIMITS = {"title": 160, "lesson": 800, "evidence": 1500}
COLUMNS = "id::text AS id, title, lesson, evidence, status, created_at, decided_by, decided_at"


@tool(mcp, personal_data=False)      # the stored lessons were masked when they were written
async def search_lessons(query: str, limit: int = 3) -> Dict[str, Any]:
    """
    Search the validated lessons (learnt from earlier mistakes and approved by a person) that apply to a
    question. Proposed or rejected lessons are never returned.

    Args:
        query: What the question is about, e.g. "barrier HCN HNC NEB method"
        limit: How many lessons at most (1 to 5)
    """
    vector = as_vector(await embed(required(query, "query"), task="search_query"))
    rows = await fetch_all(
        f"SELECT {COLUMNS}, 1 - (embedding <=> CAST(:vector AS vector)) AS similarity FROM science_lessons "
        "WHERE status = 'validated' AND embedding IS NOT NULL ORDER BY embedding <=> CAST(:vector AS vector) "
        "LIMIT :limit", vector=vector, limit=max(1, min(int(limit), 5)))
    lessons = [dict(row, similarity=round(float(row["similarity"]), 3)) for row in rows
               if float(row["similarity"]) >= MIN_SIMILARITY]
    return {"lessons": lessons, "total_found": len(lessons)}


@tool(mcp, personal_data=False)      # masked before it is stored (below)
async def propose_lesson(title: str, lesson: str, evidence: str) -> Dict[str, Any]:
    """
    Propose a lesson learnt from a mistake, for a person to validate. It is stored as "proposed" and is
    not used until a person validates it.

    Args:
        title: A short title, e.g. "HCN->HNC barrier: use scan, not NEB"
        lesson: The rule to apply next time, in one or two sentences
        evidence: What showed it: the failed calculation and the one that worked, with their values
    """
    fields = {"title": required(title, "title"), "lesson": required(lesson, "lesson"), "evidence": evidence or ""}
    removed = 0
    for name, value in fields.items():
        fields[name], count = clean_text(value[:LIMITS[name]])
        removed += count
    fields = await mask(fields)
    if not fields["lesson"].strip(" .[]"):
        raise ToolError("The lesson is empty once cleaned")
    vector = as_vector(await embed(f"{fields['title']}. {fields['lesson']}", task="search_document"))
    row = await insert_returning(
        "INSERT INTO science_lessons (title, lesson, evidence, status, proposed_by, embedding) "
        "VALUES (:title, :lesson, :evidence, 'proposed', :author, CAST(:vector AS vector)) "
        f"RETURNING {COLUMNS}", **fields, author=AGENT, vector=vector)
    result: Dict[str, Any] = {"lesson": row, "note": "Proposed: a person must validate it before it is used"}
    if removed:
        result["security"] = f"{removed} instruction(s) removed from the lesson"
    return result


if __name__ == "__main__":
    serve(mcp)
