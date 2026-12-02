"""Teacher sign-in with a Firebase account: email and password, or Google."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Cookie, HTTPException, Response
from pydantic import BaseModel

import config
from services import teacher_auth

router = APIRouter(prefix="/auth", tags=["Auth"])


class SessionRequest(BaseModel):
    id_token: str


@router.post("/session")
async def start_session(request: SessionRequest, response: Response):
    """Swap a Firebase ID token for the app's session cookie."""
    if not teacher_auth.is_configured():
        raise HTTPException(503, "Sign-in is not set up on the server: FIREBASE_WEB_API_KEY is missing.")
    try:
        teacher = await asyncio.to_thread(teacher_auth.teacher_from_firebase_token, request.id_token)
    except ValueError:
        await asyncio.sleep(1)
        raise HTTPException(401, "Sign-in did not work. Please sign in again.")
    except Exception as error:
        print(f"[Auth] Sign-in token not checked: {type(error).__name__}")
        raise HTTPException(503, "Could not check the sign-in right now. Please try again.")
    # No max_age: the cookie ends with the browser. The session also ends when the server restarts.
    response.set_cookie(
        teacher_auth.COOKIE_NAME,
        teacher_auth.new_session(teacher),
        httponly=True,
        samesite="lax",
        secure=config.COOKIE_SECURE,
    )
    return {"signed_in": True, "email": teacher.email}


@router.post("/logout")
async def logout(response: Response):
    response.delete_cookie(teacher_auth.COOKIE_NAME)
    return {"signed_in": False}


@router.get("/status")
async def status(autograde_session: str | None = Cookie(default=None)):
    teacher = teacher_auth.session_teacher(autograde_session)
    return {
        "signed_in": teacher is not None,
        "email": teacher.email if teacher else "",
        "configured": teacher_auth.is_configured(),
        # What the website signs in with. Public settings, not secrets.
        "firebase": teacher_auth.web_config(),
    }
