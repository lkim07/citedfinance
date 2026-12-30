"""Sign-up, sign-in, sign-out, current user (Phase 11-3, decision 054, docs/design/auth.md).

    POST /auth/signup   {email, password, invite_code, name?} -> session cookie
    POST /auth/login    {email, password}                     -> session cookie
    POST /auth/logout                                         -> cookie removed
    GET  /me            the signed-in user (401 if none)
    PATCH /me           {name}: display name
    POST /me/password   {current_password, new_password}: ends every session, then signs this browser in again

`current_user` is the dependency other endpoints will use (step 3). Tests replace it with
app.dependency_overrides instead of signing in for every test.
"""

import os
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "auth"))
import accounts  # noqa: E402
import quotas  # noqa: E402

COOKIE = "session"
# Always Secure in production (HTTPS). For local http development, if the browser drops the cookie, set COOKIE_SECURE=0
SECURE = os.environ.get("COOKIE_SECURE", "1") != "0"
# Other origins allowed to send write requests, comma-separated. Unset means only the local dev server (Vite).
# In production set ALLOWED_ORIGINS="" (empty): the UI and API share one origin, so the same-site check is enough
DEV_ORIGINS = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000"
EXTRA_ORIGINS = {o.strip() for o in os.environ.get("ALLOWED_ORIGINS", DEV_ORIGINS).split(",") if o.strip()}
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}

router = APIRouter()
ON_SIGNUP: list = []  # functions called right after sign-up (user_id). main.py hooks in the sample copy: auth code knows nothing about documents


def db():
    return closing(accounts.connect())


def set_cookie(response: Response, token: str) -> None:
    response.set_cookie(COOKIE, token, max_age=accounts.SESSION_DAYS * 24 * 3600, httponly=True,
                        secure=SECURE, samesite="lax", path="/")


def current_user(request: Request) -> dict:
    with db() as conn:
        user = accounts.session_user(conn, request.cookies.get(COOKIE))
    if user is None:
        raise HTTPException(401, "sign in required")
    return accounts.public(user)


class SignupIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)  # so nobody can load the server with very long argon2 inputs
    invite_code: str = Field(max_length=40)
    name: str | None = Field(default=None, max_length=80)


class LoginIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)


@router.post("/auth/signup", status_code=201)
def signup(body: SignupIn, response: Response):
    with db() as conn:
        try:
            uid = accounts.signup(conn, body.email, body.password, body.invite_code, body.name)
        except accounts.AuthError as e:
            raise HTTPException(400, str(e)) from e
        for hook in ON_SIGNUP:
            try:
                hook(uid)
            except Exception as e:  # noqa: BLE001 - sign-up succeeds even if copying samples fails (there is a restore button)
                print(f"[signup] hook failed for user {uid}: {e}", flush=True)
        set_cookie(response, accounts.create_session(conn, uid))
        return accounts.public(accounts.get_user(conn, uid))


@router.post("/auth/login")
def login(body: LoginIn, response: Response):
    with db() as conn:
        try:
            user = accounts.authenticate(conn, body.email, body.password)
        except accounts.TooManyAttempts as e:
            raise HTTPException(429, str(e)) from e
        except accounts.AuthError as e:
            raise HTTPException(401, str(e)) from e
        set_cookie(response, accounts.create_session(conn, user["id"]))
        return accounts.public(user)


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response):
    with db() as conn:
        accounts.delete_session(conn, request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/", httponly=True, secure=SECURE, samesite="lax")


@router.get("/me")
def me(user: dict = Depends(current_user)):
    with db() as conn:
        return {**user, "usage": quotas.status(conn, user)}


def check_quota(user: dict, kind: str) -> None:
    """429 when the quota is reached. Called before starting anything that costs money (LLM, LlamaParse)."""
    with db() as conn:
        try:
            quotas.check(conn, user, kind)
        except quotas.QuotaExceeded as e:
            raise HTTPException(429, e.detail()) from e


def count_usage(user: dict, kind: str) -> None:
    """Count once after the work is done. A failed record never blocks the user's answer."""
    try:
        with db() as conn:
            quotas.record(conn, user["id"], kind)
    except Exception as e:  # noqa: BLE001
        print(f"[quota] could not record {kind} for user {user['id']}: {e}")


class ProfileIn(BaseModel):
    name: str | None = Field(default=None, max_length=80)


@router.patch("/me")
def update_me(body: ProfileIn, user: dict = Depends(current_user)):
    with db() as conn:
        accounts.set_name(conn, user["id"], body.name)
        fresh = accounts.public(accounts.get_user(conn, user["id"]))
        return {**fresh, "usage": quotas.status(conn, fresh)}


class PasswordIn(BaseModel):
    current_password: str = Field(max_length=200)
    new_password: str = Field(max_length=200)


@router.post("/me/password")
def change_password(body: PasswordIn, response: Response, user: dict = Depends(current_user)):
    """Re-check the current password, so someone at an unattended browser cannot change it.
    Changing it ends every session (including other devices). This browser continues with a new session."""
    with db() as conn:
        try:
            accounts.authenticate(conn, user["email"], body.current_password)  # a wrong password is recorded; 5 locks the account
            accounts.set_password(conn, user["id"], body.new_password)
        except accounts.TooManyAttempts as e:
            raise HTTPException(429, str(e)) from e
        except accounts.AuthError as e:
            message = "current password is wrong" if "wrong email or password" in str(e) else str(e)
            raise HTTPException(400, message) from e
        set_cookie(response, accounts.create_session(conn, user["id"]))
        fresh = accounts.public(accounts.get_user(conn, user["id"]))
        return {**fresh, "usage": quotas.status(conn, fresh)}


class ProfileIn(BaseModel):
    name: str | None = Field(default=None, max_length=80)


@router.patch("/me")
def update_me(body: ProfileIn, user: dict = Depends(current_user)):
    with db() as conn:
        accounts.set_name(conn, user["id"], body.name)
        return accounts.public(accounts.get_user(conn, user["id"]))


class PasswordIn(BaseModel):
    current_password: str = Field(max_length=200)
    new_password: str = Field(max_length=200)


@router.post("/me/password")
def change_password(body: PasswordIn, response: Response, user: dict = Depends(current_user)):
    """Re-check the current password, so someone at an unattended browser cannot change it.
    Changing it ends every session (including other devices). This browser continues with a new session."""
    with db() as conn:
        try:
            accounts.authenticate(conn, user["email"], body.current_password)  # a wrong password is recorded; 5 locks the account
            accounts.set_password(conn, user["id"], body.new_password)
        except accounts.TooManyAttempts as e:
            raise HTTPException(429, str(e)) from e
        except accounts.AuthError as e:
            message = "current password is wrong" if "wrong email or password" in str(e) else str(e)
            raise HTTPException(400, message) from e
        set_cookie(response, accounts.create_session(conn, user["id"]))
        return accounts.public(accounts.get_user(conn, user["id"]))


async def check_origin(request: Request, call_next):
    """CSRF protection: reject write requests that come from another site.

    Browsers add Origin to cross-origin POSTs. It must be the same site (same address as Host) or on the allow list.
    Requests without Origin (curl, tests, server to server) are not cookie-riding attacks, so they pass.
    """
    origin = request.headers.get("origin")
    if request.method in UNSAFE and origin:
        same_site = urlsplit(origin).netloc == request.headers.get("host")
        if not (same_site or origin in EXTRA_ORIGINS):
            return JSONResponse({"detail": "cross-site request refused"}, status_code=403)
    return await call_next(request)


def install(app: FastAPI) -> None:
    """Called by main.py: attaches the router and the Origin check."""
    app.include_router(router)
    app.middleware("http")(check_origin)