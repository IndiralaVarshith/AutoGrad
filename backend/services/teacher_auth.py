"""Teacher accounts, through Firebase Authentication.

Each teacher has an account: email and password, or Google. The website signs in with
Firebase, then sends the Firebase ID token to /auth/session. The server checks the token
with the Firebase Admin SDK and sets a signed, HttpOnly cookie naming that account, so
page images and downloads work too.

Sessions belong to one run of the server. Each start makes a new secret, and the cookie
also ends when the browser closes. The website then signs in again on its own while
Firebase still remembers the account.

With no FIREBASE_WEB_API_KEY set, nobody can sign in: the app never runs open by accident.
"""

from __future__ import annotations

import base64
import contextvars
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass

import config

COOKIE_NAME = "autograde_session"
SESSION_SECONDS = 12 * 3600
# New on every start of the server: sessions from an earlier run stop working.
_RUN_SECRET = secrets.token_hex(16)


@dataclass(frozen=True)
class Teacher:
    uid: str
    email: str = ""


# The signed-in teacher for the request being handled. Set by the sign-in check in main.py.
current_teacher: contextvars.ContextVar[Teacher | None] = contextvars.ContextVar("current_teacher", default=None)


# ---------------------------------------------------------------------------
# What the website needs to sign in with Firebase. None of these is a secret.
# ---------------------------------------------------------------------------


def web_api_key() -> str:
    return os.getenv("FIREBASE_WEB_API_KEY", "").strip()


def web_config() -> dict[str, str]:
    """The Firebase settings the website signs in with, or {} when sign-in is not set up."""
    key = web_api_key()
    if not key:
        return {}
    project = os.getenv("FIREBASE_PROJECT_ID", "").strip()
    if not project:
        config.get_firestore()  # starting Firebase reads the project from the service account
        project = config.FIREBASE_PROJECT_ID
    if not key or not project:
        return {}
    return {
        "apiKey": key,
        "authDomain": os.getenv("FIREBASE_AUTH_DOMAIN", "").strip() or f"{project}.firebaseapp.com",
        "projectId": project,
    }


def is_configured() -> bool:
    return bool(web_config())


# ---------------------------------------------------------------------------
# Checking a Firebase sign-in
# ---------------------------------------------------------------------------


def teacher_from_firebase_token(id_token: str) -> Teacher:
    """Check a Firebase ID token and return its account. Raises ValueError if it is not valid."""
    config.get_firestore()  # makes sure the Firebase Admin SDK is started
    from firebase_admin import auth

    try:
        claims = auth.verify_id_token(id_token)
    except (auth.InvalidIdTokenError, auth.ExpiredIdTokenError, auth.RevokedIdTokenError, ValueError) as error:
        raise ValueError("The sign-in token is not valid.") from error
    uid = str(claims.get("uid") or claims.get("sub") or "")
    if not uid:
        raise ValueError("The sign-in token names no account.")
    return Teacher(uid=uid, email=str(claims.get("email", "")).casefold())


# ---------------------------------------------------------------------------
# The session cookie
# ---------------------------------------------------------------------------


def _signature(payload: str) -> str:
    return hmac.new(_RUN_SECRET.encode(), f"autograde-session:{payload}".encode(), hashlib.sha256).hexdigest()


def new_session(teacher: Teacher, now: float | None = None) -> str:
    expires = int((now if now is not None else time.time()) + SESSION_SECONDS)
    data = json.dumps({"u": teacher.uid, "e": teacher.email, "x": expires}, separators=(",", ":"))
    payload = base64.urlsafe_b64encode(data.encode()).decode().rstrip("=")
    return f"{payload}.{_signature(payload)}"


def session_teacher(token: str | None, now: float | None = None) -> Teacher | None:
    """The account a session cookie names, or None if it is missing, forged or expired."""
    if not token or not is_configured():
        return None
    payload, _, signature = token.partition(".")
    if not payload or not hmac.compare_digest(signature, _signature(payload)):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        uid, email, expires = str(data["u"]), str(data.get("e", "")), int(data["x"])
    except (ValueError, KeyError, TypeError):
        return None
    if not uid or expires <= (now if now is not None else time.time()):
        return None
    return Teacher(uid=uid, email=email)


def session_is_valid(token: str | None, now: float | None = None) -> bool:
    return session_teacher(token, now) is not None
