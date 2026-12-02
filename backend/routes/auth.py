"""Teacher login with the shared password, or with an allowed Google account."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Cookie, HTTPException, Response
from pydantic import BaseModel

import config
from services import teacher_auth

router = APIRouter(prefix="/auth", tags=["Auth"])


class LoginRequest(BaseModel):
    password: str


@router.post("/login")
async def login(request: LoginRequest, response: Response):
    if not teacher_auth.is_configured():
        raise HTTPException(503, "TEACHER_PASSWORD is not set on the server, so nobody can sign in.")
    if not teacher_auth.password_matches(request.password):
        await asyncio.sleep(1)  # Slows down password guessing.
        raise HTTPException(401, "That password is not right.")
    _set_session_cookie(response)
    return {"signed_in": True}


def _set_session_cookie(response: Response) -> None:
    # No max_age: the cookie ends with the browser. The session also ends when the server restarts.
    response.set_cookie(
        teacher_auth.COOKIE_NAME,
        teacher_auth.new_session(),
        httponly=True,
        samesite="lax",
        secure=config.COOKIE_SECURE,
    )


class GoogleLoginRequest(BaseModel):
    credential: str


@router.post("/google")
async def google_login(request: GoogleLoginRequest, response: Response):
    if not teacher_auth.google_is_configured():
        raise HTTPException(503, "Google sign-in is not set up on the server.")
    try:
        email = await asyncio.to_thread(teacher_auth.google_email, request.credential)
    except ValueError:
        await asyncio.sleep(1)
        raise HTTPException(401, "Google sign-in did not work. Please try again.")
    except Exception as error:
        print(f"[Auth] Google token not checked: {type(error).__name__}")
        raise HTTPException(503, "Could not reach Google to check the sign-in. Please try again.")
    if not teacher_auth.google_email_allowed(email):
        await asyncio.sleep(1)
        raise HTTPException(403, f"{email} is not allowed to sign in. Ask the admin to add it.")
    _set_session_cookie(response)
    return {"signed_in": True}


@router.post("/logout")
async def logout(response: Response):
    response.delete_cookie(teacher_auth.COOKIE_NAME)
    return {"signed_in": False}


@router.get("/status")
async def status(autograde_session: str | None = Cookie(default=None)):
    return {
        "signed_in": teacher_auth.session_is_valid(autograde_session),
        "password_configured": teacher_auth.is_configured(),
        # Empty when Google sign-in is off. A client ID is public, not a secret.
        "google_client_id": teacher_auth.google_client_id() if teacher_auth.google_is_configured() else "",
    }
