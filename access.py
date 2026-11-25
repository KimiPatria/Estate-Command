"""
Accounts, roles, estate scope and the access check on every route
(buildplan_access_reports.md Part B).

Sign-in is app accounts: a username and a scrypt-hashed password in access.db,
a random session token in an HttpOnly cookie (only its SHA-256 is stored).
Everything that knows how sign-in works is in this file, so company SSO can
replace it later without touching the routes.

Roles are sets of permissions; a route needs one permission (RULES). The
middleware applies the rule before any route runs, so a route nobody
classified is admin-only, and test_access.py fails until it is classified.

The signed-in user is in a ContextVar for the request (current()). None means
code running outside a request (scripts, evals called in-process, warm-ups):
no user, no restriction. Every HTTP request either has a user or is refused
before it reaches a route, except the PUBLIC paths.

CLI:
    python -m access create-admin <username>        (asks for the password)
    python -m access create-user <username> --role chat_user --estates EC,EB
    python -m access set-password <username>
    python -m access list
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import quote

log = logging.getLogger("epms-access")

_DB_PATH = Path(os.getenv("ACCESS_DB_PATH", str(Path(__file__).parent / "access.db")))

COOKIE = "epms_session"
IDLE_SECONDS = 12 * 3600          # a session ends after 12 hours without a request
MAX_SECONDS = 30 * 24 * 3600      # and after 30 days whatever happens
MIN_PASSWORD = 8

# ── permissions and roles ──────────────────────────────────────────────────

CHAT = "chat"                     # the chat page and its API
FORECAST = "forecast"             # the plain-language /forecast outlook (and forecasts in the chat)
FORECAST_TEAM = "forecast.team"   # analyst, compare, model health, the lab
REPORT_BUILD = "report.build"     # the report builder
ADMIN = "admin"                   # users, dashboard, evals, Estate Command, everything else

ALL_PERMS = (CHAT, FORECAST, FORECAST_TEAM, REPORT_BUILD, ADMIN)

ROLES: dict[str, dict] = {
    "admin": {"label": "Admin", "perms": frozenset(ALL_PERMS),
              "description": "Everything, including users"},
    "report_admin": {"label": "Report admin", "perms": frozenset({CHAT, REPORT_BUILD}),
                     "description": "Builds report templates; chat"},
    "forecast_viewer": {"label": "Forecast viewer", "perms": frozenset({CHAT, FORECAST}),
                        "description": "Chat and the production forecast (C-level, GMs, estate managers)"},
    "chat_user": {"label": "Chat user", "perms": frozenset({CHAT}),
                  "description": "Chat only"},
}

# Path rules, first match wins. PUBLIC needs no sign-in; SIGNED_IN needs any
# account. A path no rule matches needs ADMIN.
PUBLIC = "public"
SIGNED_IN = "signed_in"

_STATIC = ("static", "chat-static", "forecast-static", "report-static", "command-static", "access-static")

RULES: list[tuple[re.Pattern, str]] = [(re.compile(p), perm) for p, perm in [
    (r"/login", PUBLIC),
    (r"/logout", PUBLIC),
    (r"/auth/(login|logout)", PUBLIC),
    (r"/health", PUBLIC),
    (r"/favicon\.ico", PUBLIC),
    (r"/(" + "|".join(_STATIC) + r")(/.*)?", PUBLIC),
    (r"/", SIGNED_IN),                      # redirects to /chat
    (r"/me", SIGNED_IN),
    (r"/chat(/.*)?", CHAT),
    (r"/forecast", FORECAST),
    (r"/forecast/(data|sources)", FORECAST),
    (r"/forecast/.*", FORECAST_TEAM),
    (r"/model-health", FORECAST_TEAM),
    (r"/experiment(/.*)?", FORECAST_TEAM),
    (r"/report(/.*)?", REPORT_BUILD),
    (r"/admin(/.*)?", ADMIN),
    (r"/evals(/.*)?", ADMIN),
    (r"/dashboard", ADMIN),
    (r"/api/.*", ADMIN),
    (r"/command(/.*)?", ADMIN),
    (r"/gis(/.*)?", ADMIN),
    (r"/(docs|redoc|openapi\.json)(/.*)?", ADMIN),
]]

# Links the pages' navs may show, for /me (session.js hides the others).
NAV_PATHS = ["/chat", "/report", "/forecast", "/forecast/analyst", "/forecast/compare",
             "/model-health", "/experiment/forecast", "/evals", "/dashboard", "/command", "/admin/users"]


def rule_for(path: str) -> str:
    """The permission a path needs (PUBLIC, SIGNED_IN or a permission)."""
    p = path.rstrip("/") or "/"
    for pat, perm in RULES:
        if pat.fullmatch(p):
            return perm
    return ADMIN


def matched_rule(path: str) -> Optional[str]:
    """Like rule_for, but None when no rule matches (for the completeness test)."""
    p = path.rstrip("/") or "/"
    for pat, perm in RULES:
        if pat.fullmatch(p):
            return perm
    return None


# ── the user ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class User:
    id: int
    username: str
    display_name: str
    role: str
    estates: Optional[tuple[str, ...]]      # None = every estate
    active: bool = True

    @property
    def perms(self) -> frozenset:
        return ROLES.get(self.role, {}).get("perms", frozenset())

    @property
    def role_label(self) -> str:
        return ROLES.get(self.role, {}).get("label", self.role)

    def can(self, perm: str) -> bool:
        if perm == PUBLIC:
            return True
        if perm == SIGNED_IN:
            return self.active
        return self.active and perm in self.perms

    @property
    def every_estate(self) -> bool:
        return self.estates is None

    def allows(self, code: str) -> bool:
        return self.estates is None or (code or "").upper() in self.estates

    def keep(self, codes: Iterable[str]) -> list[str]:
        """The codes this user may see, in the order given."""
        return [c for c in codes if self.allows(c)]

    def public(self) -> dict:
        return {"id": self.id, "username": self.username, "display_name": self.display_name,
                "role": self.role, "role_label": self.role_label,
                "estates": list(self.estates) if self.estates is not None else None,
                "active": self.active}


_current: ContextVar[Optional[User]] = ContextVar("access_user", default=None)


def current() -> Optional[User]:
    """The signed-in user of this request; None outside a request (no restriction)."""
    return _current.get()


@contextmanager
def acting_as(user: Optional[User]):
    """Run the enclosed code as `user`: for work handed to another thread."""
    token = _current.set(user)
    try:
        yield user
    finally:
        _current.reset(token)


def allows(code: str) -> bool:
    u = current()
    return u is None or u.allows(code)


def can(perm: str) -> bool:
    u = current()
    return u is None or u.can(perm)


def owner_id() -> Optional[str]:
    """Owner key for things a user makes (chat sessions): the user id as text."""
    u = current()
    return str(u.id) if u else None


def sees_everything() -> bool:
    """Admins (and in-process code) see every user's chats."""
    u = current()
    return u is None or u.can(ADMIN)


# ── estates ────────────────────────────────────────────────────────────────

def known_estates() -> list[dict]:
    """Every estate code an account can be given, across the databases and the
    forecast: [{"code", "label", "where"}]. Codes are what the estate is called
    everywhere (BA, K3, EC, ...); the same code on two sources is one estate."""
    out: dict[str, dict] = {}

    def add(code: str, label: str, where: str) -> None:
        code = code.upper()
        e = out.setdefault(code, {"code": code, "label": label, "where": []})
        if where not in e["where"]:
            e["where"].append(where)

    try:
        import config
        for eid in config.ESTATE_ORDER:
            add(config.ESTATES[eid]["label"], config.ESTATES[eid]["label"], "Live chat")
    except Exception:
        pass
    try:
        import data_sources
        for code, ent in data_sources.get(data_sources.STAGING).entities.items():
            add(code, ent["label"], "Staging")
    except Exception:
        pass
    try:
        import forecast_sources as fs
        for src, ids in fs.SOURCE_ESTATES.items():
            for eid in ids:
                add(eid, eid.upper(), f"Forecast ({src})")
    except Exception:
        pass
    return sorted(out.values(), key=lambda e: e["code"])


def _parse_estates(value) -> Optional[tuple[str, ...]]:
    """'*' / None / [] -> None (every estate); a list or 'EC,EB' -> ('EB', 'EC')."""
    if value is None or value == "*" or value == ["*"]:
        return None
    if isinstance(value, str):
        value = [v for v in re.split(r"[,\s]+", value) if v]
    codes = sorted({str(v).strip().upper() for v in value if str(v).strip()})
    if "*" in codes:
        return None
    return tuple(codes)


# ── storage ────────────────────────────────────────────────────────────────

_init_lock = threading.Lock()
_ready_for: Optional[Path] = None


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(_DB_PATH, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    global _ready_for
    with _init_lock:
        if _ready_for == _DB_PATH:
            return
        with _connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    display_name  TEXT NOT NULL DEFAULT '',
                    password_hash TEXT NOT NULL,
                    role          TEXT NOT NULL,
                    estates       TEXT NOT NULL DEFAULT '*',
                    active        INTEGER NOT NULL DEFAULT 1,
                    created_at    REAL NOT NULL,
                    last_login    REAL
                )""")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id    INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    last_seen  REAL NOT NULL
                )""")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS audit (
                    id      INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts      REAL NOT NULL,
                    user_id INTEGER,
                    method  TEXT NOT NULL,
                    path    TEXT NOT NULL,
                    status  INTEGER
                )""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id)")
            conn.commit()
        _ready_for = _DB_PATH


def use_db(path: Path | str) -> None:
    """Point the store at another file (tests)."""
    global _DB_PATH
    _DB_PATH = Path(path)
    init_db()


def _row_user(r) -> User:
    return User(id=r["id"], username=r["username"], display_name=r["display_name"] or r["username"],
                role=r["role"], estates=_parse_estates(json.loads(r["estates"]) if r["estates"].startswith("[")
                                                       else r["estates"]),
                active=bool(r["active"]))


def _dump_estates(estates: Optional[tuple[str, ...]]) -> str:
    return "*" if estates is None else json.dumps(list(estates))


# ── passwords ──────────────────────────────────────────────────────────────

_N, _R, _P = 2 ** 14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return "scrypt${}${}${}${}${}".format(_N, _R, _P, base64.b64encode(salt).decode(),
                                          base64.b64encode(dk).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r),
                             p=int(p), dklen=len(base64.b64decode(dk)))
        return hmac.compare_digest(got, base64.b64decode(dk))
    except Exception:
        return False


class AccessError(ValueError):
    """A user-admin request that cannot be done; the message says why."""


def _check_password(password: str) -> None:
    if not password or len(password) < MIN_PASSWORD:
        raise AccessError(f"The password needs at least {MIN_PASSWORD} characters.")


# ── users ──────────────────────────────────────────────────────────────────

_USERNAME = re.compile(r"[A-Za-z0-9._@-]{2,64}")


def create_user(username: str, password: str, role: str, *, display_name: str = "",
                estates=None) -> User:
    init_db()
    username = (username or "").strip()
    if not _USERNAME.fullmatch(username):
        raise AccessError("A username is 2 to 64 letters, digits or . _ @ -")
    if role not in ROLES:
        raise AccessError(f"Unknown role {role!r}; expected one of {', '.join(ROLES)}.")
    _check_password(password)
    # Admins see every estate: the forecasting team's pages are not scoped.
    est = None if role == "admin" else _parse_estates(estates)
    with _connect() as conn:
        try:
            cur = conn.execute(
                "INSERT INTO users (username, display_name, password_hash, role, estates, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (username, (display_name or "").strip() or username, hash_password(password), role,
                 _dump_estates(est), time.time()))
        except sqlite3.IntegrityError:
            raise AccessError(f"There is already a user called {username!r}.")
        conn.commit()
        uid = cur.lastrowid
    log.info("[access] user created: %s (%s)", username, role)
    return get_user(uid)


def get_user(user_id: int) -> Optional[User]:
    init_db()
    with _connect() as conn:
        r = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return _row_user(r) if r else None


def find_user(username: str) -> Optional[User]:
    init_db()
    with _connect() as conn:
        r = conn.execute("SELECT * FROM users WHERE username = ?", ((username or "").strip(),)).fetchone()
    return _row_user(r) if r else None


def list_users() -> list[dict]:
    init_db()
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY username COLLATE NOCASE").fetchall()
    out = []
    for r in rows:
        d = _row_user(r).public()
        d["created_at"], d["last_login"] = r["created_at"], r["last_login"]
        out.append(d)
    return out


def _active_admins(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM users WHERE role = 'admin' AND active = 1").fetchone()[0]


def update_user(user_id: int, *, display_name: Optional[str] = None, role: Optional[str] = None,
                estates=..., active: Optional[bool] = None) -> User:
    init_db()
    user = get_user(user_id)
    if not user:
        raise AccessError("No such user.")
    sets, args = [], []
    if display_name is not None:
        sets.append("display_name = ?")
        args.append(display_name.strip() or user.username)
    if role is not None:
        if role not in ROLES:
            raise AccessError(f"Unknown role {role!r}.")
        sets.append("role = ?")
        args.append(role)
    if (role or user.role) == "admin":
        estates = None                 # admins see every estate (see create_user)
    if estates is not ... or role == "admin":
        sets.append("estates = ?")
        args.append(_dump_estates(_parse_estates(estates)))
    if active is not None:
        sets.append("active = ?")
        args.append(1 if active else 0)
    if not sets:
        return user
    with _connect() as conn:
        losing_admin = user.role == "admin" and user.active and (
            (role is not None and role != "admin") or active is False)
        if losing_admin and _active_admins(conn) <= 1:
            raise AccessError("This is the last active admin; make another admin first.")
        conn.execute(f"UPDATE users SET {', '.join(sets)} WHERE id = ?", (*args, user_id))
        if active is False:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        conn.commit()
    log.info("[access] user %s updated: %s", user.username, ", ".join(s.split(" ")[0] for s in sets))
    return get_user(user_id)


def set_password(user_id: int, password: str) -> None:
    _check_password(password)
    with _connect() as conn:
        cur = conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), user_id))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        conn.commit()
    if not cur.rowcount:
        raise AccessError("No such user.")


# ── sign-in ────────────────────────────────────────────────────────────────

_FAIL_WINDOW = 15 * 60
_FAIL_LIMIT_USER = 5           # failed attempts per username+address in the window
_FAIL_LIMIT_ADDR = 20          # and per address
_fails: dict[str, list[float]] = {}
_fails_lock = threading.Lock()


def _recent(key: str, now: float) -> list[float]:
    hits = [t for t in _fails.get(key, []) if now - t < _FAIL_WINDOW]
    _fails[key] = hits
    return hits


def login_blocked(username: str, addr: str) -> bool:
    now = time.time()
    with _fails_lock:
        return (len(_recent(f"u:{username.lower()}|{addr}", now)) >= _FAIL_LIMIT_USER
                or len(_recent(f"a:{addr}", now)) >= _FAIL_LIMIT_ADDR)


def _note_fail(username: str, addr: str) -> None:
    now = time.time()
    with _fails_lock:
        for key in (f"u:{username.lower()}|{addr}", f"a:{addr}"):
            _recent(key, now).append(now)


def authenticate(username: str, password: str, addr: str = "") -> Optional[User]:
    """The user, or None (wrong name or password, inactive, or too many tries)."""
    init_db()
    if login_blocked(username or "", addr):
        return None
    with _connect() as conn:
        r = conn.execute("SELECT * FROM users WHERE username = ?", ((username or "").strip(),)).fetchone()
    # Hash something even for an unknown name, so timing does not tell names apart.
    ok = verify_password(password or "", r["password_hash"] if r else hash_password("x" * 12))
    if not r or not ok or not r["active"]:
        _note_fail(username or "", addr)
        return None
    with _connect() as conn:
        conn.execute("UPDATE users SET last_login = ? WHERE id = ?", (time.time(), r["id"]))
        conn.commit()
    return _row_user(r)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(user: User) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with _connect() as conn:
        conn.execute("INSERT INTO sessions (token_hash, user_id, created_at, last_seen) VALUES (?, ?, ?, ?)",
                     (_hash_token(token), user.id, now, now))
        conn.execute("DELETE FROM sessions WHERE last_seen < ? OR created_at < ?",
                     (now - IDLE_SECONDS, now - MAX_SECONDS))
        conn.commit()
    return token


def end_session(token: Optional[str]) -> None:
    if not token:
        return
    with _connect() as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash_token(token),))
        conn.commit()


def session_user(token: Optional[str]) -> Optional[User]:
    """The active user a session token belongs to, or None (unknown, expired, inactive)."""
    if not token:
        return None
    init_db()
    now = time.time()
    th = _hash_token(token)
    with _connect() as conn:
        r = conn.execute(
            "SELECT s.created_at AS s_created, s.last_seen AS s_seen, u.* FROM sessions s "
            "JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?", (th,)).fetchone()
        if not r:
            return None
        if now - r["s_seen"] > IDLE_SECONDS or now - r["s_created"] > MAX_SECONDS or not r["active"]:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (th,))
            conn.commit()
            return None
        if now - r["s_seen"] > 60:                 # one write a minute is enough
            conn.execute("UPDATE sessions SET last_seen = ? WHERE token_hash = ?", (now, th))
            conn.commit()
    return _row_user(r)


def audit(user: Optional[User], method: str, path: str, status: Optional[int]) -> None:
    try:
        with _connect() as conn:
            conn.execute("INSERT INTO audit (ts, user_id, method, path, status) VALUES (?, ?, ?, ?, ?)",
                         (time.time(), user.id if user else None, method, path[:300], status))
            conn.commit()
    except Exception as exc:                       # never fail a request over the log
        log.warning("[access] audit write failed: %s", exc)


# ── the middleware ─────────────────────────────────────────────────────────

# For the local dev server and its browser tests only: requests from this
# machine with no session are treated as this user. Never set it where the app
# is reached through a proxy on the same host (every request would be local).
DEV_AUTOLOGIN = os.getenv("ACCESS_DEV_AUTOLOGIN", "").strip()
_LOOPBACK = {"127.0.0.1", "::1", "localhost"}
if DEV_AUTOLOGIN:
    log.warning("[access] ACCESS_DEV_AUTOLOGIN=%s: local requests without a session are signed in as "
                "that user. Development only.", DEV_AUTOLOGIN)

_AUDITED = re.compile(r"/(chat/(message|stream)|report/(generate|templates/[^/]+/(run|export)|run)"
                      r"|forecast/data|admin/.*|auth/(login|logout))")


def _cookie(scope, name: str) -> Optional[str]:
    for k, v in scope.get("headers") or []:
        if k == b"cookie":
            for part in v.decode("latin-1").split(";"):
                key, _, val = part.strip().partition("=")
                if key == name:
                    return val
    return None


def _header(scope, name: bytes) -> str:
    for k, v in scope.get("headers") or []:
        if k == name:
            return v.decode("latin-1")
    return ""


def resolve(scope) -> Optional[User]:
    user = session_user(_cookie(scope, COOKIE))
    if user is None and DEV_AUTOLOGIN:
        client = (scope.get("client") or ("",))[0]
        if client in _LOOPBACK:
            user = find_user(DEV_AUTOLOGIN)
            if user and not user.active:
                user = None
    return user


def _wants_page(scope) -> bool:
    return scope.get("method") == "GET" and "text/html" in _header(scope, b"accept")


_FORBIDDEN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>EPMS · No access</title>
<link rel="stylesheet" href="/forecast-static/theme.css"><link rel="stylesheet" href="/access-static/access.css">
</head><body><main class="acc-center"><div class="acc-card">
<h1>No access to this page</h1><p class="acc-sub">Your account ({role}) can't open {path}. Ask an admin if you need it.</p>
<p><a class="acc-btn" href="/chat">Back to the chat</a> <a class="acc-link" href="/logout">Sign out</a></p>
</div></main></body></html>"""


class AccessMiddleware:
    """Pure ASGI, so the ContextVar it sets is seen by the route (and by the
    worker thread a sync route runs on: anyio copies the context)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        path = scope.get("path") or "/"
        perm = rule_for(path)
        user = None if perm == PUBLIC and not path.startswith("/auth/logout") else resolve(scope)
        if perm == PUBLIC and user is None and path in ("/login",):
            user = resolve(scope)                  # the login page skips the form when signed in
        scope.setdefault("state", {})["user"] = user

        if perm != PUBLIC and (user is None or not user.can(perm)):
            return await self._refuse(scope, send, user, perm, path)

        status_box: dict = {}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status_box["status"] = message.get("status")
            await send(message)

        token = _current.set(user)
        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            _current.reset(token)
            if scope["type"] == "http" and _AUDITED.fullmatch(path.rstrip("/")):
                audit(user, scope.get("method", ""), path, status_box.get("status"))

    async def _refuse(self, scope, send, user, perm, path):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4403})
            return
        qs = scope.get("query_string", b"").decode("latin-1")
        if user is None:
            if _wants_page(scope):
                nxt = path + (f"?{qs}" if qs else "")
                return await _respond(send, 303, b"", [(b"location", f"/login?next={quote(nxt)}".encode())])
            return await _respond(send, 401, json.dumps({"detail": "Sign in first."}).encode(),
                                  [(b"content-type", b"application/json")])
        if _wants_page(scope):
            body = _FORBIDDEN_PAGE.format(role=user.role_label, path=path).encode()
            return await _respond(send, 403, body, [(b"content-type", b"text/html; charset=utf-8")])
        return await _respond(send, 403, json.dumps(
            {"detail": f"Your account ({user.role_label}) can't use this."}).encode(),
            [(b"content-type", b"application/json")])


async def _respond(send, status: int, body: bytes, headers: list):
    await send({"type": "http.response.start", "status": status,
                "headers": headers + [(b"content-length", str(len(body)).encode()),
                                      (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": body})


def links_for(user: User) -> dict[str, bool]:
    return {p: user.can(rule_for(p)) for p in NAV_PATHS}


# ── CLI ────────────────────────────────────────────────────────────────────

def _main(argv: Optional[list[str]] = None) -> int:
    import argparse
    import getpass

    ap = argparse.ArgumentParser(prog="python -m access", description="Manage EPMS app accounts.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("create-admin", help="create an admin account")
    a.add_argument("username")
    a.add_argument("--display-name", default="")
    u = sub.add_parser("create-user", help="create an account")
    u.add_argument("username")
    u.add_argument("--role", required=True, choices=list(ROLES))
    u.add_argument("--estates", default="*", help="comma-separated codes (EC,EB) or * for every estate")
    u.add_argument("--display-name", default="")
    p = sub.add_parser("set-password", help="reset a password (signs the user out everywhere)")
    p.add_argument("username")
    sub.add_parser("list", help="list accounts")
    args = ap.parse_args(argv)

    def ask_password() -> str:
        pw = os.getenv("ACCESS_NEW_PASSWORD") or getpass.getpass("Password: ")
        if not os.getenv("ACCESS_NEW_PASSWORD") and getpass.getpass("Again: ") != pw:
            raise AccessError("The two passwords differ.")
        return pw

    init_db()
    try:
        if args.cmd == "create-admin":
            user = create_user(args.username, ask_password(), "admin", display_name=args.display_name)
            print(f"Created admin {user.username}.")
        elif args.cmd == "create-user":
            user = create_user(args.username, ask_password(), args.role, display_name=args.display_name,
                               estates=args.estates)
            print(f"Created {user.role_label} {user.username}, estates: "
                  f"{'all' if user.estates is None else ', '.join(user.estates)}.")
        elif args.cmd == "set-password":
            user = find_user(args.username)
            if not user:
                raise AccessError(f"No user called {args.username!r}.")
            set_password(user.id, ask_password())
            print(f"Password reset for {user.username}.")
        elif args.cmd == "list":
            for d in list_users():
                est = "all" if d["estates"] is None else ",".join(d["estates"])
                print(f"{d['username']:<20} {d['role_label']:<16} estates={est:<16} "
                      f"{'active' if d['active'] else 'inactive'}")
    except AccessError as exc:
        print(f"Error: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
