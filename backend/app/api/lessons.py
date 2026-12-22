"""Lessons of the science agent (app/services/lessons.py); access: the science agent (app/main.py).

    GET  /api/v1/lessons?status=proposed|validated|rejected   the lessons, the newest first (all without status)
    POST /api/v1/lessons/<id>/validate                        the agent applies it from now on  {reason?, trace_id?}
    POST /api/v1/lessons/<id>/reject                          the agent never reads it          {reason?, trace_id?}

A decision returns the lesson as GET lists it; 404 for an unknown lesson, 409 when it was already decided.
"""
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import User, current_user
from app.core.database import get_db
from app.models.lesson import LessonStatus
from app.services import lessons

router = APIRouter()


class Decision(BaseModel):
    reason: Optional[str] = None
    # MLflow trace of the chat turn that proposed the lesson (done event: trace.mlflow_trace_id). Only a
    # trace id is accepted: it goes into the path of an MLflow API call made with the backend's credentials
    trace_id: Optional[str] = Field(default=None, pattern=r"^tr-[0-9a-f]{32}$")


@router.get("")
async def list_lessons(status: Optional[LessonStatus] = None, db: AsyncSession = Depends(get_db)):
    return await lessons.list_lessons(db, status)


async def _decide(db: AsyncSession, lesson_id: UUID, status: LessonStatus, body: Optional[Decision], user: User):
    body = body or Decision()
    try:
        decided = await lessons.decide(db, lesson_id, status, user, body.reason, body.trace_id)
    except lessons.LessonAlreadyDecided as e:
        raise HTTPException(status_code=409, detail=str(e))
    if decided is None:
        raise HTTPException(status_code=404, detail=f"Lesson {lesson_id} not found")
    return decided


@router.post("/{lesson_id}/validate")
async def validate(lesson_id: UUID, body: Optional[Decision] = None,
                   user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return await _decide(db, lesson_id, LessonStatus.validated, body, user)


@router.post("/{lesson_id}/reject")
async def reject(lesson_id: UUID, body: Optional[Decision] = None,
                 user: User = Depends(current_user), db: AsyncSession = Depends(get_db)):
    return await _decide(db, lesson_id, LessonStatus.rejected, body, user)
