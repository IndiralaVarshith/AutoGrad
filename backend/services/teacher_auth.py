"""One shared teacher password, from the TEACHER_PASSWORD environment setting.

Logging in sets a signed, HttpOnly cookie, so page images and downloads work too. With no
password set, every protected route refuses: the app never runs open by accident.

Sessions belong to one run of the server. Each start makes a new secret, so starting the
app again always begins at the sign-in page, and the cookie also ends when the browser
closes.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time

COOKIE_NAME = "autograde_session"
SESSION_SECONDS = 12 * 3600
# New on every start of the server: sessions from an earlier run stop working.
_RUN_SECRET = secrets.token_hex(16)


def _password() -> str:
    return os.getenv("TEACHER_PASSWORD", "")


def is_configured() -> bool:
    return bool(_password())


def password_matches(attempt: str) -> bool:
    expected = _password()
    return bool(expected) and hmac.compare_digest(attempt.encode(), expected.encode())


def _signature(expires: str) -> str:
    key = f"{_password()}:{_RUN_SECRET}".encode()
    return hmac.new(key, f"autograde-session:{expires}".encode(), hashlib.sha256).hexdigest()


def new_session(now: float | None = None) -> str:
    expires = str(int((now if now is not None else time.time()) + SESSION_SECONDS))
    return f"{expires}.{_signature(expires)}"


def session_is_valid(token: str | None, now: float | None = None) -> bool:
    if not token or not is_configured():
        return False
    expires, _, signature = token.partition(".")
    if not expires.isdigit() or not hmac.compare_digest(signature, _signature(expires)):
        return False
    return int(expires) > (now if now is not None else time.time())


# ---------------------------------------------------------------------------
# Optional Google sign-in, next to the password.
#
# Off unless GOOGLE_CLIENT_ID is set. Only the Google accounts listed in
# GOOGLE_ALLOWED_EMAILS can sign in this way: any other Google account is refused.
# A Google sign-in gives the same session cookie as the password.
# ---------------------------------------------------------------------------


def google_client_id() -> str:
    return os.getenv("GOOGLE_CLIENT_ID", "").strip()


def google_allowed_emails() -> set[str]:
    raw = os.getenv("GOOGLE_ALLOWED_EMAILS", "")
    return {email.strip().casefold() for email in raw.split(",") if email.strip()}


def google_is_configured() -> bool:
    # Sessions are signed with the password, so Google sign-in needs it set too.
    return bool(google_client_id() and google_allowed_emails() and is_configured())


def google_email(credential: str) -> str:
    """Check a Google sign-in token and return its verified email, lower case.

    Raises ValueError when the token is not a valid Google token for this app.
    """
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token

    claims = id_token.verify_oauth2_token(credential, google_requests.Request(), google_client_id())
    if not claims.get("email_verified"):
        raise ValueError("This Google account's email is not verified.")
    return str(claims.get("email", "")).casefold()


def google_email_allowed(email: str) -> bool:
    return bool(email) and email.casefold() in google_allowed_emails()
