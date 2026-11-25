"""Helpers for tests that call the app through TestClient: every route but the
public ones needs a signed-in account (access.py), so tests sign one in.

conftest.py points the account store at a temporary file for the whole run,
so tests never touch the real access.db.
"""

import itertools

import access

_seq = itertools.count(1)
PASSWORD = "test-password-123"


def make_user(role: str = "admin", estates=None, username: str | None = None) -> access.User:
    name = username or f"t_{role}_{next(_seq)}"
    return access.create_user(name, PASSWORD, role, estates=estates)


def sign_in(client, role: str = "admin", estates=None, username: str | None = None) -> access.User:
    """Create an account and sign the TestClient in as it (the cookie stays on the client)."""
    user = make_user(role, estates, username)
    r = client.post("/auth/login", json={"username": user.username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return user
