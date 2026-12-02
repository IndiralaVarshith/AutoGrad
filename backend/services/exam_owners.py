"""Which teacher account owns each exam. Each account sees and changes only its own exams.

An exam is claimed when its question paper is first set up, in exam_owners/{exam_id}.
Exam IDs are shared by every account, so an ID another account uses is refused.

Exams made before accounts existed have no owner record. They belong to the account
whose email is OLD_EXAMS_OWNER_EMAIL; without that setting nobody sees them.
"""

from __future__ import annotations

import os
import time

from fastapi import HTTPException

import config
from services.teacher_auth import Teacher, current_teacher

COLLECTION = "exam_owners"


class ExamTaken(Exception):
    """Another account already uses this exam ID."""


def _old_exams_owner() -> str:
    return os.getenv("OLD_EXAMS_OWNER_EMAIL", "").strip().casefold()


def _owns_old_exams(teacher: Teacher) -> bool:
    owner = _old_exams_owner()
    return bool(owner) and teacher.email.casefold() == owner


def _db():
    db = config.get_firestore()
    if db is None:
        raise HTTPException(503, "Firestore is unavailable.")
    return db


def _record(db, exam_id: str) -> dict | None:
    doc = db.collection(COLLECTION).document(exam_id).get()
    return (doc.to_dict() or {}) if doc.exists else None


def _exam_exists(db, exam_id: str) -> bool:
    """True when anything is already stored for this exam."""
    from services.db import db_service

    return bool(db_service.get_exam(exam_id) or db_service.get_question_paper(exam_id))


def _teacher() -> Teacher:
    teacher = current_teacher.get()
    if teacher is None:
        raise HTTPException(401, "Please sign in.")
    return teacher


def can_access(exam_id: str, teacher: Teacher) -> bool:
    record = _record(_db(), exam_id)
    if record is not None:
        return record.get("uid") == teacher.uid
    return _owns_old_exams(teacher)


def require(exam_id: str) -> None:
    """Stop the request unless the signed-in teacher owns this exam.

    Another account's exam looks exactly like one that does not exist.
    """
    exam_id = str(exam_id or "").strip()
    if not can_access(exam_id, _teacher()):
        raise HTTPException(404, f"There is no exam '{exam_id}'.")


def claim(exam_id: str) -> None:
    """Make the signed-in teacher the owner of a new exam, or check they already own it.

    Raises HTTP 409 when another account uses this exam ID.
    """
    exam_id = str(exam_id or "").strip()
    teacher = _teacher()
    db = _db()
    record = _record(db, exam_id)
    if record is not None:
        if record.get("uid") != teacher.uid:
            raise HTTPException(409, f"The exam ID '{exam_id}' is already used. Please choose a different one.")
        return
    if _exam_exists(db, exam_id) and not _owns_old_exams(teacher):
        raise HTTPException(409, f"The exam ID '{exam_id}' is already used. Please choose a different one.")
    db.collection(COLLECTION).document(exam_id).set({
        "exam_id": exam_id,
        "uid": teacher.uid,
        "email": teacher.email,
        "created_at": time.time(),
    })


def visible_exam_ids(exam_ids: list[str]) -> set[str]:
    """Of these exams, the ones the signed-in teacher may see."""
    teacher = _teacher()
    db = _db()
    owners = {doc.id: (doc.to_dict() or {}).get("uid") for doc in db.collection(COLLECTION).stream()}
    old = _owns_old_exams(teacher)
    return {
        exam_id for exam_id in exam_ids
        if owners.get(exam_id) == teacher.uid or (exam_id not in owners and old)
    }


def forget(exam_id: str) -> None:
    """Drop the owner record when an exam is deleted, so its ID is free again."""
    db = config.get_firestore()
    if db is not None:
        db.collection(COLLECTION).document(str(exam_id or "").strip()).delete()
