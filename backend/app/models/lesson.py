"""Lessons of the science chat agent (table science_lessons, database/init.sql).

The MCP server "memory" writes them ("proposed") and searches the validated ones by their embedding;
the backend only lists them and records a person's decision (app/services/lessons.py). The embedding
column is not mapped: the backend never reads it.
"""
import enum
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import Column, DateTime, Text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

from app.core.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class LessonStatus(str, enum.Enum):
    """The CHECK constraint of science_lessons.status."""
    proposed = "proposed"     # written by the agent, waiting for a person: never read back by the agent
    validated = "validated"   # the agent applies it from now on
    rejected = "rejected"


class ScienceLesson(Base):
    __tablename__ = "science_lessons"

    id = Column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    title = Column(Text, nullable=False)
    lesson = Column(Text, nullable=False)
    evidence = Column(Text)                 # what showed the mistake (e.g. the unconverged NEB result)
    status = Column(Text, nullable=False, default=LessonStatus.proposed.value)
    proposed_by = Column(Text)              # the user of the conversation where the agent proposed it
    session_id = Column(Text)               # that conversation (chat session id = A2A context id)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    decided_by = Column(Text)               # OpenShift user name of the person who validated or rejected it
    decided_at = Column(DateTime(timezone=True))
    decision_reason = Column(Text)
