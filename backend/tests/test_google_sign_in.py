"""Optional Google sign-in: off by default, and only listed accounts get in."""

import pytest
from fastapi.testclient import TestClient

import main
from services import teacher_auth


@pytest.fixture
def google_on(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_ALLOWED_EMAILS", "Teacher@School.org, second@school.org")

    def fake_email(credential):
        if credential == "bad":
            raise ValueError("not a Google token")
        return credential.casefold()

    monkeypatch.setattr(teacher_auth, "google_email", fake_email)


def test_google_sign_in_is_off_unless_set_up(monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_ALLOWED_EMAILS", raising=False)
    client = TestClient(main.app)
    assert client.get("/auth/status").json()["google_client_id"] == ""
    assert client.post("/auth/google", json={"credential": "x"}).status_code == 503


def test_an_allowed_google_account_signs_in(google_on):
    client = TestClient(main.app)
    assert client.get("/auth/status").json()["google_client_id"] == "test-client.apps.googleusercontent.com"
    assert client.get("/exam/list").status_code == 401
    response = client.post("/auth/google", json={"credential": "teacher@school.org"})
    assert response.status_code == 200
    assert client.get("/auth/status").json()["signed_in"] is True


def test_other_google_accounts_and_bad_tokens_are_refused(google_on):
    client = TestClient(main.app)
    assert client.post("/auth/google", json={"credential": "stranger@gmail.com"}).status_code == 403
    assert client.post("/auth/google", json={"credential": "bad"}).status_code == 401
    assert client.get("/auth/status").json()["signed_in"] is False


def test_the_password_still_works_with_google_on(google_on):
    client = TestClient(main.app)
    assert client.post("/auth/login", json={"password": "test-password"}).status_code == 200
    assert client.get("/auth/status").json()["signed_in"] is True
