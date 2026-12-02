"""Each teacher account sees and changes only its own exams. Runs on the emulator."""

import time

import pytest
from fastapi import HTTPException

import main
from models.schemas import PaperResult, QuestionGrade
from routes import upload as upload_route
from services import exam_owners, teacher_auth
from services.db import db_service
from tests.conftest import signed_in_client

ALICE = teacher_auth.Teacher(uid="alice-uid", email="alice@school.org")
BOB = teacher_auth.Teacher(uid="bob-uid", email="bob@school.org")
alice = signed_in_client(ALICE.uid, ALICE.email)
bob = signed_in_client(BOB.uid, BOB.email)


def as_teacher(teacher):
    return teacher_auth.current_teacher.set(teacher)


@pytest.fixture
def alices_exam():
    if not db_service.is_connected():
        pytest.skip("The Firestore emulator is not connected.")
    exam = f"acct-{time.time_ns()}"
    token = as_teacher(ALICE)
    try:
        exam_owners.claim(exam)
    finally:
        teacher_auth.current_teacher.reset(token)
    db_service.save_exam(exam, total_marks=2.0)
    result = PaperResult(
        hall_ticket="HT1", exam_id=exam, max_total=2.0, total_score=1.0, flagged_count=1,
        status="NEEDS_REVIEW", questions=[QuestionGrade(
            question_number=1, max_marks=2.0, routing="FLAGGED", suggested_score=1.0,
            grader_score=1.0, flag_reason="LOW_CONFIDENCE", extracted_text="words",
        )],
    )
    db_service.save_grading_result(exam, "HT1", result)
    yield exam
    exam_owners.forget(exam)


def exam_paths():
    """Every route with an exam in its address, with a request for each."""
    paths = main.app.openapi()["paths"]
    found = [
        (method.upper(), path)
        for path, methods in paths.items() if "{exam_id}" in path
        for method in methods
    ]
    assert len(found) >= 15, found  # the schema really lists the app's routes
    return found


@pytest.mark.parametrize("method,path", list(exam_paths()))
def test_another_account_cannot_reach_an_exam_through_any_route(alices_exam, method, path):
    url = (
        path.replace("{exam_id}", alices_exam).replace("{hall_ticket}", "HT1")
        .replace("{page_number}", "1")
    )
    if path.endswith("draft-criteria"):
        response = bob.request(method, url, files={"answer_key": ("key.csv", b"1,A")})
    else:
        response = bob.request(method, url, json={})
    assert response.status_code == 404, (method, url, response.status_code, response.text[:200])


@pytest.mark.parametrize("path,body", [
    ("/review/confirm", {"hall_ticket": "HT1", "question_number": 1}),
    ("/review/edit", {"hall_ticket": "HT1", "question_number": 1, "new_score": 2.0}),
    ("/review/confirm-blanks", {"hall_ticket": "HT1"}),
    ("/review/approve", {"hall_ticket": "HT1"}),
    ("/exam/rubric/approve", {"rubric": []}),
])
def test_another_account_cannot_change_an_exam_by_naming_it_in_the_body(alices_exam, path, body):
    response = bob.post(path, json={"exam_id": alices_exam, **body})
    assert response.status_code == 404, response.text[:200]
    assert db_service.get_grading_result(alices_exam, "HT1")["questions"][0]["routing"] == "FLAGGED"


def test_another_account_cannot_upload_to_an_exam(alices_exam):
    response = bob.post("/upload", data={"exam_id": alices_exam}, files={"files": ("a.pdf", b"%PDF-1.4 x")})
    assert response.status_code == 404
    response = bob.post("/evaluate", data={"exam_id": alices_exam, "hall_ticket": "HT9"}, files={"file": ("a.pdf", b"%PDF-1.4 x")})
    assert response.status_code == 404


def test_the_owner_still_reaches_their_exam(alices_exam):
    assert alice.get(f"/results/{alices_exam}").status_code == 200
    assert alice.get(f"/results/{alices_exam}/HT1").status_code == 200
    assert alice.get(f"/exam/{alices_exam}").status_code == 200
    response = alice.post("/review/confirm", json={"exam_id": alices_exam, "hall_ticket": "HT1", "question_number": 1})
    assert response.status_code == 200


def test_each_account_lists_only_its_own_exams(alices_exam):
    assert alices_exam in [e["exam_id"] for e in alice.get("/exam").json()["exams"]]
    assert alices_exam not in [e["exam_id"] for e in bob.get("/exam").json()["exams"]]


def test_an_exam_id_in_use_is_refused_and_freed_when_deleted(alices_exam):
    token = as_teacher(BOB)
    try:
        with pytest.raises(HTTPException) as refused:
            exam_owners.claim(alices_exam)
        assert refused.value.status_code == 409
    finally:
        teacher_auth.current_teacher.reset(token)
    assert alice.delete(f"/exam/{alices_exam}").status_code == 200
    token = as_teacher(BOB)
    try:
        exam_owners.claim(alices_exam)  # free now
        assert exam_owners.can_access(alices_exam, BOB)
        assert not exam_owners.can_access(alices_exam, ALICE)
    finally:
        teacher_auth.current_teacher.reset(token)


def test_old_exams_without_an_owner_belong_only_to_the_old_owner_email():
    if not db_service.is_connected():
        pytest.skip("The Firestore emulator is not connected.")
    exam = f"old-{time.time_ns()}"
    db_service.save_exam(exam)
    old_owner = signed_in_client("old-owner-uid", "teacher@test.local")
    assert old_owner.get(f"/exam/{exam}").status_code == 200
    assert bob.get(f"/exam/{exam}").status_code == 404
    assert exam in [e["exam_id"] for e in old_owner.get("/exam").json()["exams"]]
    assert exam not in [e["exam_id"] for e in bob.get("/exam").json()["exams"]]
    db_service.delete_exam(exam)


def test_another_accounts_job_looks_like_no_job(alices_exam, monkeypatch):
    class Job:
        exam_id = alices_exam

    monkeypatch.setattr(upload_route.queue_manager, "get_job", lambda job_id: Job())
    for method, url in [("get", "/evaluate/jobs/j1"), ("post", "/evaluate/jobs/j1/retry"), ("post", "/evaluate/jobs/j1/cancel")]:
        response = getattr(bob, method)(url)
        assert response.status_code == 404 and response.json()["detail"] == "Evaluation job was not found."
