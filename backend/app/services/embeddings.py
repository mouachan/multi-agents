"""Embedding of a processed case's document, so that later cases find it as a precedent.

The RAG MCP server (retrieve_similar_claims / _reclamations, retrieve_historical_tenders) compares a new
case's text with these embeddings. Same text, truncation and model as data-init (EMBEDDING_SOURCES):
"search_document: " before the text (nomic-embed-text task prefix; the MCP servers embed the searched
text as "search_query: ", backend/mcp_servers/shared/ogx.py), and for a claim its English description
before its French document, so that an English search finds it. A failure is logged only: the
decision is already saved.
"""
import logging

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.domains import DomainSpec

logger = logging.getLogger(__name__)

MAX_CHARS = 2000  # the MCP servers embed the first 2000 characters
DOCUMENT_PREFIX = "search_document: "
WITH_ENGLISH_DESCRIPTION = {"claims"}   # domains whose metadata.description_en is embedded too


async def embed_case_document(db: AsyncSession, spec: DomainSpec, case_id) -> bool:
    """Embed the latest OCR text of the case if it has no embedding yet; True when one was created."""
    table = spec.document_model
    document = (await db.execute(
        select(table)
        .where(getattr(table, spec.fk) == case_id, table.raw_ocr_text.isnot(None),
               table.raw_ocr_text != "", table.embedding.is_(None))
        .order_by(table.created_at.desc()).limit(1)
    )).scalar_one_or_none()
    if document is None:
        return False
    try:
        text = document.raw_ocr_text
        if spec.name in WITH_ENGLISH_DESCRIPTION:
            case = await db.get(spec.model, case_id)
            description = (case.meta or {}).get("description_en") if case else None
            if description:
                text = f"{description}\n\n{text}"
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{settings.ogx_endpoint}/v1/embeddings",
                json={"model": settings.ogx_embedding_model, "input": DOCUMENT_PREFIX + text[:MAX_CHARS].strip()},
            )
            resp.raise_for_status()
            document.embedding = resp.json()["data"][0]["embedding"]
        await db.commit()
        logger.info("Embedded the %s document of %s", spec.entity, case_id)
        return True
    except Exception as e:
        await db.rollback()
        logger.warning("Embedding of the %s document of %s failed: %s", spec.entity, case_id, e)
        return False
