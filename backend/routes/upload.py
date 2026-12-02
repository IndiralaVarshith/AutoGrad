"""
AutoGrade — Upload Routes

POST /upload    — Many answer sheets, graded one at a time in the background queue
POST /evaluate  — One sheet now, ahead of the queue
GET  /queue/... — Queue progress, resume and retry
"""

from __future__ import annotations

import json
import hashlib
import logging
import os
import re
import time
import uuid
from io import BytesIO
from pathlib import Path
from typing import Any

from fastapi import (
    APIRouter, UploadFile, File, Form, HTTPException
)
from fastapi.responses import JSONResponse
from PIL import Image

from config import get_storage_bucket
from services import exam_owners
from services.gemini_client import DailyLimitReached, GeminiCallFailed, RunBudget, RunCapReached, get_client
from services.gemini_paper import rubric_total_problems
from services.calibration import applies_to, has_teacher_decisions
from services.gemini_sheet import grade_sheet
from models.schemas import PaperResult, QuestionRubric
from services.upload_limits import read_limited
from services import sheet_zip
import config
from services.queue_manager import queue_manager, QueueJob
from services import sheet_store
from services.db import db_service
from services.timing import log_timing, timed_stage


router = APIRouter(tags=["Upload"])
_logger = logging.getLogger(__name__)


ALLOWED_MIME = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}


# =========================================================
# POST /upload
# =========================================================

@router.post("/upload")
async def upload_answer_sheets(
    exam_id: str = Form(...),
    files: list[UploadFile] = File(...),
    student_meta: str = Form("[]"),
    expected_rubric_version: str = Form(""),
):
    """
    Upload one or more answer sheet images/PDFs.
    Stores to Firebase Storage, queues grading in background.
    """
    exam_owners.require(exam_id)

    # Parse student metadata
    try:
        meta_list = json.loads(student_meta)
    except json.JSONDecodeError:
        meta_list = []

    # Load approved rubric from Firestore (or accept from meta)
    rubric_list, total_marks, rubric_version, rubric_fingerprint = _load_rubric_bundle(exam_id)
    if not rubric_list:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Cannot evaluate answer sheets: No approved rubric found for exam '{exam_id}'. "
                f"Please generate and approve the grading rubric before evaluating student answer sheets."
            ),
        )
    _check_expected_version(exam_id, expected_rubric_version, rubric_version)

    # A zip becomes the sheets inside it, so each goes through exactly the same steps below
    # as a sheet uploaded on its own.
    files, meta_list, skipped = await _unpack_zips(files, meta_list)

    queued = 0
    conflicts: list[str] = []

    for idx, file in enumerate(files):
        upload_started_at = time.perf_counter()
        if not file.filename:
            raise HTTPException(400, f"Uploaded file at position {idx + 1} has no filename.")

        ext = Path(file.filename).suffix.lower()
        mime = ALLOWED_MIME.get(ext)
        if not mime:
            raise HTTPException(400, f"Unsupported answer-sheet file type: {ext or 'unknown'}.")

        # Determine student info. The file name is the fallback: a position-based
        # name would let a second batch overwrite the first batch's results.
        fallback = _ticket_from_filename(file.filename)
        if idx < len(meta_list) and isinstance(meta_list[idx], dict):
            hall_ticket = str(meta_list[idx].get("hall_ticket") or fallback).strip()
            name = meta_list[idx].get("name", "")
        else:
            hall_ticket = fallback
            name = ""

        with timed_stage(
            "pdf_upload_validation",
            detail=f"Reading and validating {file.filename}",
        ):
            file_bytes = await read_limited(file)
            if not file_bytes:
                raise HTTPException(400, f"Answer-sheet file '{file.filename}' is empty.")
            _validate_answer_sheet_bytes(file_bytes, ext)
        file_sha256 = hashlib.sha256(file_bytes).hexdigest()

        _forget_lost_result(exam_id, hall_ticket)
        if _ticket_taken_by_another_file(exam_id, hall_ticket, file_sha256):
            conflicts.append(file.filename)
            continue

        queue_manager.enqueue(
            exam_id=exam_id,
            hall_ticket=hall_ticket,
            student_name=name,
            file_bytes=file_bytes,
            file_ext=ext,
            mime_type=mime,
            original_filename=file.filename,
            rubric_fingerprint=rubric_fingerprint,
            rubric_version=rubric_version,
            rubric_total_marks=total_marks,
            rubric_data=[question.model_dump() for question in rubric_list],
        )
        log_timing(
            "answer_sheet_upload",
            upload_started_at,
            exam_id=exam_id,
            byte_count=len(file_bytes),
            file_sha256=file_sha256,
        )

        queued += 1

    # Start sequential background worker
    queue_manager.start_worker(_execute_grading_job)

    return {
        "queued": queued,
        "exam_id": exam_id,
        "status": "QUEUED",
        "conflicts": conflicts,
        "skipped": skipped,
        "message": (
            f"Queued {queued} answer sheets. They are graded one at a time."
            + (
                f" Not queued, because that student already has a different sheet: {', '.join(conflicts)}."
                if conflicts else ""
            )
            + (f" Left out of the zip: {', '.join(skipped)}." if skipped else "")
        ),
    }


async def _unpack_zips(
    files: list[UploadFile], meta_list: list,
) -> tuple[list[UploadFile], list, list[str]]:
    """Replace each zip with the sheets inside it, as if they had been chosen one by one.

    Each sheet keeps its own file name, so its roll number comes from its name as usual. A zip's
    own roll number and name (if the page sent any) belong to no student, so they are dropped.
    """
    if not any((file.filename or "").lower().endswith(".zip") for file in files):
        return files, meta_list, []
    out_files: list[UploadFile] = []
    out_meta: list = []
    skipped: list[str] = []
    for idx, file in enumerate(files):
        meta = meta_list[idx] if idx < len(meta_list) else {}
        if not (file.filename or "").lower().endswith(".zip"):
            out_files.append(file)
            out_meta.append(meta)
            continue
        with timed_stage("pdf_upload_validation", detail=f"Unpacking {file.filename}"):
            contents = sheet_zip.read_sheets(await read_limited(file, config.MAX_ZIP_MB), file.filename)
        for sheet in contents.sheets:
            out_files.append(UploadFile(file=BytesIO(sheet.data), filename=sheet.filename, size=len(sheet.data)))
            out_meta.append({})
        skipped += [f"{file.filename}: {item}" for item in contents.skipped]
    return out_files, out_meta, skipped


# =========================================================
# JOB PROCESSOR
# =========================================================

def _execute_grading_job(job: QueueJob):
    """Execute evaluation for one student paper from the queue."""
    file_path = job.file_path
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Spooled answer sheet not found: {file_path}")

    def update_stage(stage: str, detail: str = "") -> None:
        queue_manager.update_job_stage(job.job_id, stage, detail)

    def check_hash(file_bytes: bytes) -> None:
        actual_hash = hashlib.sha256(file_bytes).hexdigest()
        if job.file_sha256 and actual_hash != job.file_sha256:
            raise RuntimeError("Spooled answer-sheet hash changed after upload.")

    file_bytes = Path(file_path).read_bytes()
    check_hash(file_bytes)
    settings = _marking_settings(job.exam_id, job.rubric_version, job.hall_ticket)
    calibration_id = (settings.get("calibration") or {}).get("calibration_id", "")

    # A restart or retry after the save must not pay again or undo a teacher's edits. The
    # same file and marks are graded again only to follow a new calibration, and only while
    # the teacher has not touched the sheet.
    saved = db_service.get_grading_result(job.exam_id, job.hall_ticket) if db_service.is_connected() else None
    if (
        saved
        and job.file_sha256
        and saved.get("source_sha256") == job.file_sha256
        and str(saved.get("rubric_version", "")) == str(job.rubric_version)
        and (has_teacher_decisions(saved) or saved.get("calibration_id", "") == calibration_id)
    ):
        return PaperResult.model_validate(
            {key: value for key, value in saved.items() if key in PaperResult.model_fields}
        )

    rubric_list: list[QuestionRubric]
    rubric_total_marks = job.rubric_total_marks
    if job.rubric_data:
        rubric_list = [QuestionRubric(**question) for question in job.rubric_data]
    else:
        rubric_list, rubric_total_marks, _, _ = _load_rubric_bundle(job.exam_id)
    if not rubric_list:
        raise RuntimeError(f"No approved rubric is available for exam '{job.exam_id}'.")

    with timed_stage(
        "firebase_storage",
        job_id=job.job_id,
        on_stage=update_stage,
        detail="Saving the uploaded source sheet",
    ):
        # The local copy is what the review screen shows. Cloud storage is an extra.
        sheet_store.save(job.exam_id, job.hall_ticket, job.file_ext.lower(), file_bytes)
        # The local disk can be wiped (a free host sleeping or restarting), so the pages
        # are also kept in Firestore. Marking goes ahead even if this fails.
        try:
            sheet_store.save_pages(job.exam_id, job.hall_ticket, job.file_ext.lower(), file_bytes)
        except Exception as error:
            _logger.warning("Lasting copy of the sheet's pages was not saved: %s", error)
        try:
            _store_to_firebase(
                job.exam_id,
                job.hall_ticket,
                job.original_filename or Path(file_path).name,
                file_bytes,
            )
        except RuntimeError as error:
            _logger.warning("Cloud copy of the sheet was not saved: %s", error)

    with timed_stage(
        "submission_record",
        job_id=job.job_id,
        on_stage=update_stage,
        detail="Recording the evaluation job",
    ):
        if db_service.is_connected():
            db_service.save_submission(
                exam_id=job.exam_id,
                student_id=job.hall_ticket,
                file_reference=(
                    f"exams/{job.exam_id}/sheets/{job.hall_ticket}/"
                    f"{job.original_filename or Path(file_path).name}"
                ),
                status="EVALUATING",
            )

    try:
        result = grade_sheet(
            exam_id=job.exam_id,
            hall_ticket=job.hall_ticket,
            student_name=job.student_name,
            file_bytes=file_bytes,
            extension=job.file_ext.lower(),
            rubric_list=rubric_list,
            source_file_reference=(
                f"exams/{job.exam_id}/sheets/{job.hall_ticket}/"
                f"{job.original_filename or Path(file_path).name}"
            ),
            rubric_version=job.rubric_version,
            total_marks=rubric_total_marks or None,
            source_sha256=job.file_sha256,
            run=_batch_run(job.exam_id),
            on_stage=update_stage,
            **settings,
        )
        # Deleted while it was being graded: the teacher asked for it gone, so keep it gone.
        if queue_manager.get_job(job.job_id) is None:
            raise RuntimeError(f"{job.hall_ticket} was deleted while it was being graded.")
        db_service.save_grading_result(job.exam_id, job.hall_ticket, result)
        _finish_batch_if_done(job)
        return result
    except (DailyLimitReached, RunCapReached):
        raise  # The sheet goes back in line. It has not failed.
    except GeminiCallFailed as error:
        if not error.transient:
            _update_submission_failure(job, error)
        raise
    except Exception as error:
        _update_submission_failure(job, error)
        raise


# One budget per batch: the cap covers a whole upload, not each sheet.
_batch_runs: dict[str, RunBudget] = {}


def _marking_settings(exam_id: str, rubric_version: str, hall_ticket: str = "") -> dict[str, Any]:
    """How this exam's teacher wants sheets marked: strictness, own rules and calibration.

    Only the version the sheet was queued against counts. If that cannot be read, the
    configured default is used rather than another version's rules. The calibration sheet
    itself is never marked against its own example.
    """
    settings: dict[str, Any] = {}
    try:
        rubric = db_service.get_approved_rubric(exam_id) or {}
        chosen = db_service.get_calibration(exam_id)
    except Exception:
        return settings
    if not rubric_version or str(rubric.get("version", "")) == str(rubric_version):
        settings["marking_style"] = str(rubric.get("marking_style") or "")
        settings["marking_notes"] = str(rubric.get("marking_notes") or "")
    if applies_to(chosen, rubric_version) and chosen.get("hall_ticket") != hall_ticket:
        settings["calibration"] = chosen
    return settings


def _batch_run(exam_id: str) -> RunBudget:
    if exam_id not in _batch_runs:
        _batch_runs[exam_id] = get_client().new_run(f"{exam_id}-{uuid.uuid4().hex[:6]}")
    return _batch_runs[exam_id]


def _finish_batch_if_done(job: QueueJob) -> None:
    if not queue_manager.exam_has_pending_jobs(job.exam_id, other_than=job.job_id):
        _batch_runs.pop(job.exam_id, None)


def _check_expected_version(exam_id: str, expected: str, current: str) -> None:
    """The page names the marks the teacher picked. Different marks now means stop."""
    if expected.strip() and expected.strip() != str(current):
        raise HTTPException(
            409,
            f"The approved marks for exam '{exam_id}' changed since you chose this question paper "
            f"(you chose version {expected.strip()}, it is now version {current}). "
            "Nothing was uploaded. Choose the paper again and check it.",
        )


def _ticket_from_filename(filename: str) -> str:
    return re.sub(r"[^\w.-]+", "_", Path(filename).stem).strip("._") or "UNNAMED"


def _forget_lost_result(exam_id: str, hall_ticket: str) -> None:
    """A finished job whose saved marks are gone, say after a database reset, is forgotten,
    so uploading the sheet again grades it again instead of pointing at nothing."""
    finished = [
        job for job in queue_manager.get_exam_jobs(exam_id)
        if job.hall_ticket == hall_ticket and job.status in ("COMPLETE", "NEEDS_REVIEW")
    ]
    if not finished or not db_service.is_connected():
        return
    if db_service.get_grading_result(exam_id, hall_ticket) is None:
        queue_manager.remove_jobs(exam_id, hall_ticket)


def _ticket_taken_by_another_file(exam_id: str, hall_ticket: str, file_sha256: str) -> bool:
    return any(
        job.hall_ticket == hall_ticket and job.file_sha256 != file_sha256 and job.status != "CANCELLED"
        for job in queue_manager.get_exam_jobs(exam_id)
    )


def _update_submission_failure(job: QueueJob, error: Exception) -> None:
    if not db_service.is_connected() or queue_manager.get_job(job.job_id) is None:
        return  # A deleted sheet stays deleted, failure or not.
    teacher_review_required = bool(
        getattr(error, "requires_teacher_validation", False)
        or getattr(error, "teacher_validation_required", False)
    )
    status = (
        "NEEDS_REVIEW" if teacher_review_required
        else "TIMED_OUT" if "timeout" in str(error).lower()
        else "FAILED"
    )
    try:
        db_service.save_submission(
            exam_id=job.exam_id,
            student_id=job.hall_ticket,
            file_reference=(
                f"exams/{job.exam_id}/sheets/{job.hall_ticket}/"
                f"{job.original_filename or Path(job.file_path).name}"
            ),
            status=status,
        )
    except Exception:
        _logger.exception("Could not persist failed submission status for job %s", job.job_id)


# =========================================================
# POST /evaluate (Single Student Direct Evaluation)
# =========================================================

@router.post("/evaluate")
async def evaluate_single_student(
    exam_id: str = Form(...),
    hall_ticket: str = Form(...),
    file: UploadFile = File(...),
    student_name: str = Form(""),
    expected_rubric_version: str = Form(""),
):
    """
    Accept one student answer sheet for persistent background evaluation.
    """
    exam_owners.require(exam_id)
    request_started_at = time.perf_counter()
    if not file.filename:
        raise HTTPException(400, "Answer sheet file is required.")

    ext = Path(file.filename).suffix.lower()
    mime = ALLOWED_MIME.get(ext)
    if not mime:
        raise HTTPException(400, "Answer sheet must be a PDF, JPG, or PNG document.")

    if not exam_id.strip() or not hall_ticket.strip():
        raise HTTPException(400, "Exam ID and hall ticket are required.")

    upload_started_at = time.perf_counter()
    file_bytes = await read_limited(file)
    if not file_bytes:
        raise HTTPException(400, "Uploaded answer sheet file is empty.")
    page_count = _validate_answer_sheet_bytes(file_bytes, ext)
    file_sha256 = hashlib.sha256(file_bytes).hexdigest()
    log_timing(
        "pdf_upload_validation",
        upload_started_at,
        exam_id=exam_id.strip(),
        byte_count=len(file_bytes),
        page_count=page_count,
        file_sha256=file_sha256,
    )

    rubric_started_at = time.perf_counter()
    rubric_list, total_marks, rubric_version, rubric_fingerprint = _load_rubric_bundle(
        exam_id.strip()
    )
    log_timing(
        "approved_rubric_retrieval",
        rubric_started_at,
        exam_id=exam_id.strip(),
        rubric_version=rubric_version,
        question_count=len(rubric_list),
    )
    if not rubric_list:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Evaluation blocked: No approved rubric exists for exam '{exam_id}'. "
                f"You must generate and approve the grading rubric before evaluating answer sheets."
            ),
        )
    _check_expected_version(exam_id.strip(), expected_rubric_version, rubric_version)

    job = queue_manager.enqueue(
        exam_id=exam_id.strip(),
        hall_ticket=hall_ticket.strip(),
        student_name=student_name.strip() or hall_ticket.strip(),
        file_bytes=file_bytes,
        file_ext=ext,
        mime_type=mime,
        original_filename=file.filename,
        rubric_fingerprint=rubric_fingerprint,
        rubric_version=rubric_version,
        rubric_total_marks=total_marks,
        rubric_data=[question.model_dump() for question in rubric_list],
        priority=True,  # "Grade one now" goes ahead of any waiting batch.
    )
    queue_manager.start_worker(_execute_grading_job)
    log_timing(
        "evaluation_job_acceptance",
        request_started_at,
        job_id=job.job_id,
        status=job.status,
        file_sha256=file_sha256,
    )
    return JSONResponse(
        status_code=202,
        content={
            "success": True,
            "job_id": job.job_id,
            "exam_id": job.exam_id,
            "hall_ticket": job.hall_ticket,
            "status": job.status,
            "current_stage": job.current_stage,
            "stage_detail": job.stage_detail or "Evaluation queued",
        },
    )


def _require_job_owner(job_id: str) -> None:
    """A job of another account's exam looks exactly like a job that does not exist."""
    job = queue_manager.get_job(job_id)
    if job is None:
        raise HTTPException(404, "Evaluation job was not found.")
    try:
        exam_owners.require(job.exam_id)
    except HTTPException as error:
        if error.status_code == 404:
            raise HTTPException(404, "Evaluation job was not found.") from None
        raise


@router.get("/evaluate/jobs/{job_id}")
def get_evaluation_job(job_id: str):
    """Return actual stage/status and, when ready, the persisted full result."""
    _require_job_owner(job_id)
    job = queue_manager.get_job(job_id)
    if job is None:
        raise HTTPException(404, "Evaluation job was not found.")
    return {
        "job_id": job.job_id,
        "exam_id": job.exam_id,
        "hall_ticket": job.hall_ticket,
        "status": job.status,
        "current_stage": job.current_stage,
        "stage_detail": job.stage_detail,
        "attempt_count": job.attempt_count,
        "max_attempts": job.max_attempts,
        "error_code": job.error_code,
        "error": job.error_message,
        "score": job.score if job.result is not None and job.status in {"COMPLETE", "NEEDS_REVIEW"} else None,
        "max_score": job.max_score if job.result is not None and job.status in {"COMPLETE", "NEEDS_REVIEW"} else None,
        "result": job.result if job.status in {"COMPLETE", "NEEDS_REVIEW"} else None,
        "updated_at": job.updated_at,
    }


@router.post("/evaluate/jobs/{job_id}/retry")
def retry_evaluation_job(job_id: str):
    """Retry a failed job within its bounded attempt limit."""
    _require_job_owner(job_id)
    try:
        job = queue_manager.retry_job(job_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    except FileNotFoundError as error:
        raise HTTPException(410, str(error)) from error
    if job is None:
        raise HTTPException(404, "Evaluation job was not found.")
    queue_manager.start_worker(_execute_grading_job)
    return {
        "job_id": job.job_id,
        "status": job.status,
        "current_stage": job.current_stage,
        "stage_detail": job.stage_detail,
    }


@router.post("/evaluate/jobs/{job_id}/cancel")
def cancel_evaluation_job(job_id: str):
    """Cancel a queued evaluation or request cancellation at the next stage boundary."""
    _require_job_owner(job_id)
    existing = queue_manager.get_job(job_id)
    if existing is None:
        raise HTTPException(404, "Evaluation job was not found.")
    if existing.status in {"COMPLETE", "NEEDS_REVIEW", "FAILED", "TIMED_OUT", "CANCELLED"}:
        raise HTTPException(409, f"Evaluation job is already {existing.status.lower()}.")
    job = queue_manager.request_cancel(job_id)
    return {
        "job_id": job.job_id,
        "status": job.status,
        "current_stage": job.current_stage,
        "stage_detail": job.stage_detail,
    }


# =========================================================
# QUEUE STATUS & RETRY ROUTES
# =========================================================

@router.get("/queue/{exam_id}")
def get_queue_status(exam_id: str):
    """Retrieve full batch queue status for an examination."""
    exam_owners.require(exam_id)
    jobs = queue_manager.get_exam_jobs(exam_id)
    return {
        "exam_id": exam_id,
        **queue_manager.pause_status(),
        "total_jobs": len(jobs),
        "pending": sum(1 for j in jobs if j.status == "PENDING"),
        "processing": sum(1 for j in jobs if j.status == "PROCESSING"),
        "completed": sum(1 for j in jobs if j.status == "COMPLETE"),
        "needs_review": sum(1 for j in jobs if j.status == "NEEDS_REVIEW"),
        "failed": sum(1 for j in jobs if j.status == "FAILED"),
        "timed_out": sum(1 for j in jobs if j.status == "TIMED_OUT"),
        "cancelled": sum(1 for j in jobs if j.status == "CANCELLED"),
        "jobs": [
            {
                "job_id": j.job_id,
                "hall_ticket": j.hall_ticket,
                "student_name": j.student_name,
                "status": j.status,
                "current_stage": j.current_stage,
                "stage_detail": j.stage_detail,
                "attempt_count": j.attempt_count,
                "max_attempts": j.max_attempts,
                "score": j.score,
                "max_score": j.max_score,
                "error_code": j.error_code,
                "error": j.error_message,
                "updated_at": j.updated_at,
            }
            for j in jobs
        ],
    }


@router.post("/queue/{exam_id}/resume")
def resume_queue(exam_id: str):
    """Start a new run after the call cap stopped the queue."""
    exam_owners.require(exam_id)
    _batch_runs.pop(exam_id, None)
    queue_manager.resume()
    queue_manager.start_worker(_execute_grading_job)
    return {"exam_id": exam_id, **queue_manager.pause_status()}


@router.post("/queue/{exam_id}/retry/{hall_ticket}")
def retry_failed_job(exam_id: str, hall_ticket: str):
    """Retry an individual failed student job without restarting completed ones."""
    exam_owners.require(exam_id)
    matching = [
        job for job in queue_manager.get_exam_jobs(exam_id)
        if job.hall_ticket == hall_ticket
    ]
    if not matching:
        raise HTTPException(404, f"No evaluation job found for {hall_ticket}.")
    job = max(matching, key=lambda candidate: candidate.created_at)
    try:
        retried = queue_manager.retry_job(job.job_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    except FileNotFoundError as error:
        raise HTTPException(410, str(error)) from error
    queue_manager.start_worker(_execute_grading_job)
    return {"success": True, "job_id": retried.job_id, "status": retried.status}


# =========================================================
# HELPERS
# =========================================================

def _load_rubric_bundle(
    exam_id: str,
) -> tuple[list[QuestionRubric], float, str, str]:
    """Load and fingerprint the complete approved rubric snapshot."""
    if not db_service.is_connected():
        raise HTTPException(503, "Firestore is unavailable; approved rubric cannot be loaded.")
    try:
        rubric_doc = db_service.get_approved_rubric(exam_id)
        if not rubric_doc:
            return [], 0.0, "", ""

        questions = rubric_doc.get("questions", [])
        rubric_list = [QuestionRubric(**q) for q in questions]
        total_marks_value = rubric_doc.get("total_marks")
        calculated, problems, _ = rubric_total_problems(questions, None)
        if problems:
            raise HTTPException(
                409,
                f"Approved rubric for exam '{exam_id}' cannot be used: {' '.join(problems)} "
                "Fix and re-approve it before grading.",
            )
        if total_marks_value is None or float(total_marks_value) <= 0:
            total_marks_value = calculated
        elif abs(float(total_marks_value) - calculated) > 0.01:
            raise HTTPException(
                409,
                f"Approved rubric for exam '{exam_id}' is inconsistent: its total is "
                f"{float(total_marks_value):g}, but its questions add up to {calculated:g}. "
                "Fix and re-approve it before grading.",
            )
        total_marks = float(total_marks_value)
        if total_marks <= 0:
            raise ValueError(f"Approved rubric for exam '{exam_id}' has no positive total marks.")
        fingerprint_payload = {
            "version": rubric_doc.get("version", 1),
            "total_marks": total_marks,
            "questions": [question.model_dump() for question in rubric_list],
        }
        fingerprint = hashlib.sha256(
            json.dumps(fingerprint_payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return (
            rubric_list,
            total_marks,
            str(rubric_doc.get("version", "1")),
            fingerprint,
        )
    except HTTPException:
        raise
    except Exception as error:
        _logger.exception("Could not load approved rubric for exam %s", exam_id)
        raise HTTPException(503, f"Could not load the approved rubric: {error}") from error


def _validate_answer_sheet_bytes(file_bytes: bytes, extension: str) -> int:
    """Validate the actual document and return its page count."""
    try:
        if extension == ".pdf":
            import fitz
            with fitz.open(stream=file_bytes, filetype="pdf") as document:
                if document.page_count < 1:
                    raise ValueError("PDF contains no pages.")
                return document.page_count

        with Image.open(BytesIO(file_bytes)) as image:
            image.verify()
        return 1
    except Exception as error:
        raise HTTPException(400, f"Could not read the uploaded answer sheet: {error}") from error


def _store_to_firebase(
    exam_id: str,
    hall_ticket: str,
    filename: str,
    file_bytes: bytes,
):
    """Upload answer sheet image to Firebase Storage."""
    try:
        bucket = get_storage_bucket()
        if bucket is None:
            return

        blob = bucket.blob(
            f"exams/{exam_id}/sheets/{hall_ticket}/{filename}"
        )
        blob.upload_from_string(file_bytes)
        _logger.info("Stored answer-sheet source at %s", blob.name)

    except Exception as error:
        _logger.exception("Could not store answer sheet in Firebase Storage")
        raise RuntimeError(f"Firebase Storage upload failed: {error}") from error
