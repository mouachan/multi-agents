"""Lessons of the science agent: a person decides which ones the agent may use.

    1. after correcting itself, the agent proposes a lesson (tool propose_lesson of the MCP server
       "memory", status "proposed"); the chat shows it under the answer ("lessons" of the done event,
       app/services/chat/turn.py)
    2. a person who may use the science agent validates or rejects it (decide()): who, when and why are
       kept with the lesson, and recorded as human feedback on the MLflow trace of the chat turn. A
       validated lesson can still be rejected (withdrawn: the agent stops using it); a rejection is final
    3. the agent only reads the validated lessons back (search_lessons filters on the status)

No tool can validate a lesson, and a feedback found in MLflow is never taken as a validation: the
agents may write to MLflow, so only this table says what a person decided.
"""
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import tracing
from app.core.auth import User
from app.models.lesson import LessonStatus, ScienceLesson

FEEDBACK_NAME = "lesson_decision"   # MLflow assessment on the trace of the turn that proposed the lesson


class LessonAlreadyDecided(ValueError):
    """The lesson was validated or rejected before (shown to the person as is)."""


def lesson_to_api(lesson: ScienceLesson) -> Dict[str, Any]:
    return {"id": str(lesson.id), "title": lesson.title, "lesson": lesson.lesson, "evidence": lesson.evidence,
            "status": lesson.status, "proposed_by": lesson.proposed_by, "session_id": lesson.session_id,
            "created_at": lesson.created_at, "decided_by": lesson.decided_by, "decided_at": lesson.decided_at,
            "decision_reason": lesson.decision_reason}


async def list_lessons(db: AsyncSession, status: Optional[LessonStatus] = None) -> List[Dict[str, Any]]:
    """The lessons (of one status, or all), the newest first."""
    query = select(ScienceLesson).order_by(ScienceLesson.created_at.desc())
    if status is not None:
        query = query.where(ScienceLesson.status == status.value)
    return [lesson_to_api(lesson) for lesson in (await db.execute(query)).scalars().all()]


async def decide(db: AsyncSession, lesson_id: UUID, status: LessonStatus, user: User,
                 reason: Optional[str] = None, trace_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Validate or reject a proposed lesson, or withdraw a validated one; None when there is no such lesson."""
    reason = (reason or "").strip() or None
    changeable = [LessonStatus.proposed.value]
    if status == LessonStatus.rejected:
        changeable.append(LessonStatus.validated.value)
    # One statement: of two people deciding at the same time, the second gets "already decided"
    # instead of overwriting the first decision
    decided = (await db.execute(
        update(ScienceLesson)
        .where(ScienceLesson.id == lesson_id, ScienceLesson.status.in_(changeable))
        .values(status=status.value, decided_by=user.username, decided_at=datetime.now(timezone.utc),
                decision_reason=reason)
        .returning(ScienceLesson)
    )).scalar_one_or_none()
    if decided is None:
        existing = await db.get(ScienceLesson, lesson_id)
        if existing is None:
            return None
        raise LessonAlreadyDecided(f"This lesson was already {existing.status} by {existing.decided_by or 'someone'}")
    await db.commit()
    # After the commit, and log_feedback only logs its failures: MLflow down never undoes a decision
    await tracing.log_feedback(trace_id, FEEDBACK_NAME, status.value, user.username,
                               f'Lesson "{decided.title}"' + (f": {reason}" if reason else ""))
    return lesson_to_api(decided)
