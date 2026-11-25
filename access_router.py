"""
Sign-in, sign-out, /me and user admin (buildplan_access_reports.md Part B).

Pages:  GET /login, GET /logout, GET /admin/users
API:    POST /auth/login, POST /auth/logout, GET /me,
        GET /admin/users/data, POST /admin/users, PATCH /admin/users/{id},
        POST /admin/users/{id}/password
The middleware in access.py has already checked the permission for every
path here (/admin/* needs ADMIN).
"""

import logging
import os
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

import access

log = logging.getLogger("epms-access")

ACCESS_STATIC_DIR = Path(__file__).parent / "access_static"
_NO_CACHE = {"Cache-Control": "no-cache"}

router = APIRouter(tags=["access"])


def _secure(request: Request) -> bool:
    if os.getenv("ACCESS_COOKIE_SECURE", "").lower() in ("1", "true", "yes"):
        return True
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return proto == "https"


def _safe_next(nxt: Optional[str]) -> str:
    """Only a path on this site: never '//host' or 'https://...'."""
    nxt = (nxt or "").strip()
    if not nxt.startswith("/") or nxt.startswith("//") or "\\" in nxt:
        return "/chat"
    if nxt.startswith(("/login", "/logout", "/auth/")):
        return "/chat"
    return nxt


def _user(request: Request) -> Optional[access.User]:
    return (request.scope.get("state") or {}).get("user")


# ── pages ──────────────────────────────────────────────────────────────────

@router.get("/login")
def login_page(request: Request, next: Optional[str] = None):
    if _user(request):
        return RedirectResponse(_safe_next(next), status_code=303)
    return FileResponse(ACCESS_STATIC_DIR / "login.html", headers=_NO_CACHE)


@router.get("/logout")
def logout_page(request: Request):
    access.end_session(request.cookies.get(access.COOKIE))
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(access.COOKIE, path="/")
    return resp


@router.get("/admin/users")
def users_page():
    return FileResponse(ACCESS_STATIC_DIR / "users.html", headers=_NO_CACHE)


# ── sign-in API ────────────────────────────────────────────────────────────

class LoginRequest(BaseModel):
    username: str
    password: str
    next: Optional[str] = None


@router.post("/auth/login")
def login(req: LoginRequest, request: Request):
    addr = request.client.host if request.client else ""
    if access.login_blocked(req.username or "", addr):
        return JSONResponse(status_code=429, content={
            "detail": "Too many attempts. Wait 15 minutes, or ask an admin to reset your password."})
    user = access.authenticate(req.username, req.password, addr)
    if not user:
        log.info("[access] failed sign-in for %r from %s", (req.username or "")[:64], addr)
        return JSONResponse(status_code=401, content={"detail": "Wrong username or password."})
    token = access.start_session(user)
    resp = JSONResponse({"ok": True, "next": _safe_next(req.next), "user": user.public()})
    resp.set_cookie(access.COOKIE, token, httponly=True, samesite="lax", secure=_secure(request),
                    path="/", max_age=access.MAX_SECONDS)
    log.info("[access] %s signed in from %s", user.username, addr)
    return resp


@router.post("/auth/logout")
def logout(request: Request):
    access.end_session(request.cookies.get(access.COOKIE))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(access.COOKIE, path="/")
    return resp


@router.get("/me")
def me(request: Request):
    user = _user(request)
    return {**user.public(), "perms": sorted(user.perms), "links": access.links_for(user)}


# ── user admin ─────────────────────────────────────────────────────────────

class NewUser(BaseModel):
    username: str
    password: str
    role: str
    display_name: str = ""
    estates: Optional[list[str]] = None        # None = every estate


class UserChange(BaseModel):
    display_name: Optional[str] = None
    role: Optional[str] = None
    estates: Optional[list[str]] = None
    every_estate: Optional[bool] = None        # true = every estate (estates ignored)
    active: Optional[bool] = None


class PasswordChange(BaseModel):
    password: str


def _fail(exc: Exception, status: int = 400) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": str(exc)})


@router.get("/admin/users/data")
def users_data():
    return {
        "users": access.list_users(),
        "roles": [{"id": k, "label": v["label"], "description": v["description"],
                   "perms": sorted(v["perms"])} for k, v in access.ROLES.items()],
        "estates": access.known_estates(),
    }


@router.post("/admin/users")
def users_create(req: NewUser):
    try:
        user = access.create_user(req.username, req.password, req.role, display_name=req.display_name,
                                  estates=req.estates if req.estates else None)
    except access.AccessError as exc:
        return _fail(exc)
    return user.public()


@router.patch("/admin/users/{user_id}")
def users_update(user_id: int, req: UserChange, request: Request):
    me_ = _user(request)
    if me_ and me_.id == user_id and req.active is False:
        return _fail(access.AccessError("You can't deactivate your own account."))
    estates = ...
    if req.every_estate:
        estates = None
    elif req.estates is not None:
        if not req.estates:
            return _fail(access.AccessError("Pick at least one estate, or give every estate."))
        estates = req.estates
    try:
        user = access.update_user(user_id, display_name=req.display_name, role=req.role,
                                  estates=estates, active=req.active)
    except access.AccessError as exc:
        return _fail(exc, 404 if "No such user" in str(exc) else 400)
    return user.public()


@router.post("/admin/users/{user_id}/password")
def users_password(user_id: int, req: PasswordChange):
    try:
        access.set_password(user_id, req.password)
    except access.AccessError as exc:
        return _fail(exc, 404 if "No such user" in str(exc) else 400)
    return {"ok": True}
