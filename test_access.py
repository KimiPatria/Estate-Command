"""Accounts, roles and estate scope (buildplan_access_reports.md Part B).

No LLM and no database: SQL runs are captured, forecast payloads are faked.
"""
import time

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Mount

import access
import access_testing
import sql_scope


@pytest.fixture(scope="module")
def app():
    import dashboard_server
    return dashboard_server.app


def client_for(app, role=None, estates=None):
    c = TestClient(app)
    if role:
        c.user = access_testing.sign_in(c, role, estates)
    return c


# ── every route is classified ──────────────────────────────────────────────

def _all_paths(routes, prefix=""):
    """Every served path, walking into included routers (FastAPI 0.139 wraps them)."""
    for r in routes:
        if hasattr(r, "original_router"):
            ctx = getattr(r, "include_context", None)
            yield from _all_paths(r.original_router.routes, prefix + (getattr(ctx, "prefix", "") or ""))
        elif isinstance(r, Mount):
            yield prefix + r.path + "/x.css"
        else:
            yield prefix + r.path


def test_every_route_has_an_explicit_rule(app):
    paths = list(_all_paths(app.routes))
    assert len(paths) > 150 and "/chat/stream" in paths and "/gis/blocks" in paths
    unclassified = [p for p in paths if access.matched_rule(p.replace("{", "").replace("}", "")) is None]
    assert not unclassified, f"routes with no access rule (add them to access.RULES): {unclassified}"


@pytest.mark.parametrize("path,perm", [
    ("/login", access.PUBLIC), ("/health", access.PUBLIC), ("/chat-static/chat.css", access.PUBLIC),
    ("/", access.SIGNED_IN), ("/me", access.SIGNED_IN),
    ("/chat", access.CHAT), ("/chat/stream", access.CHAT),
    ("/forecast", access.FORECAST), ("/forecast/data", access.FORECAST), ("/forecast/sources", access.FORECAST),
    ("/forecast/analyst", access.FORECAST_TEAM), ("/forecast/model-health", access.FORECAST_TEAM),
    ("/model-health", access.FORECAST_TEAM), ("/experiment/forecast", access.FORECAST_TEAM),
    ("/report", access.REPORT_BUILD), ("/report/templates", access.REPORT_BUILD),
    ("/admin/users", access.ADMIN), ("/dashboard", access.ADMIN), ("/api/generate", access.ADMIN),
    ("/command", access.ADMIN), ("/gis/blocks", access.ADMIN), ("/evals", access.ADMIN),
    ("/docs", access.ADMIN), ("/something-new", access.ADMIN),
])
def test_rules(path, perm):
    assert access.rule_for(path) == perm


ROLE_MATRIX = {
    #                    chat   forecast  team   report  admin
    "admin":           (True,  True,     True,  True,   True),
    "report_admin":    (True,  False,    False, True,   False),
    "forecast_viewer": (True,  True,     False, False,  False),
    "chat_user":       (True,  False,    False, False,  False),
}


@pytest.mark.parametrize("role", list(ROLE_MATRIX))
def test_role_permissions(role):
    u = access.User(1, "x", "x", role, None)
    got = tuple(u.can(p) for p in (access.CHAT, access.FORECAST, access.FORECAST_TEAM,
                                   access.REPORT_BUILD, access.ADMIN))
    assert got == ROLE_MATRIX[role]


# ── the middleware ─────────────────────────────────────────────────────────

def test_signed_out_page_redirects_to_login(app):
    r = TestClient(app).get("/chat?theme=dark", headers={"accept": "text/html"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login?next=/chat%3Ftheme%3Ddark"


def test_signed_out_api_is_401(app):
    r = TestClient(app).get("/chat/sessions")
    assert r.status_code == 401


def test_public_paths_need_no_account(app):
    c = TestClient(app)
    assert c.get("/health").status_code == 200
    assert c.get("/login").status_code == 200
    assert c.get("/access-static/session.js").status_code == 200


@pytest.mark.parametrize("role,path,status", [
    ("chat_user", "/report/templates", 403),
    ("chat_user", "/forecast/sources", 403),
    ("chat_user", "/admin/users/data", 403),
    ("report_admin", "/forecast/sources", 403),
    ("forecast_viewer", "/report/templates", 403),
    ("forecast_viewer", "/forecast/model-health", 403),
    ("admin", "/admin/users/data", 200),
    ("chat_user", "/chat/sessions", 200),
])
def test_role_reaches_only_its_routes(app, role, path, status):
    assert client_for(app, role).get(path).status_code == status


def test_forbidden_page_is_html(app):
    r = client_for(app, "chat_user").get("/report", headers={"accept": "text/html"})
    assert r.status_code == 403 and "No access to this page" in r.text


def test_me_lists_the_links_the_account_may_open(app):
    me = client_for(app, "forecast_viewer", ["EC"]).get("/me").json()
    assert me["role"] == "forecast_viewer" and me["estates"] == ["EC"]
    assert me["links"]["/chat"] and me["links"]["/forecast"]
    assert not me["links"]["/report"] and not me["links"]["/forecast/analyst"] and not me["links"]["/admin/users"]


# ── sign-in ────────────────────────────────────────────────────────────────

def test_password_hash_round_trip():
    h = access.hash_password("correct horse")
    assert h.startswith("scrypt$") and access.verify_password("correct horse", h)
    assert not access.verify_password("wrong", h)


def test_wrong_password_and_rate_limit(app):
    user = access_testing.make_user("chat_user")
    c = TestClient(app)
    for _ in range(5):
        assert c.post("/auth/login", json={"username": user.username, "password": "nope-nope"}).status_code == 401
    r = c.post("/auth/login", json={"username": user.username, "password": access_testing.PASSWORD})
    assert r.status_code == 429


def test_logout_ends_the_session(app):
    c = client_for(app, "chat_user")
    assert c.get("/me").status_code == 200
    c.post("/auth/logout")
    assert c.get("/me").status_code == 401


def test_inactive_account_is_signed_out(app):
    c = client_for(app, "chat_user")
    access.update_user(c.user.id, active=False)
    assert c.get("/me").status_code == 401
    r = c.post("/auth/login", json={"username": c.user.username, "password": access_testing.PASSWORD})
    assert r.status_code == 401


def test_idle_session_expires(app):
    c = client_for(app, "chat_user")
    with access._connect() as conn:
        conn.execute("UPDATE sessions SET last_seen = ? WHERE user_id = ?",
                     (time.time() - access.IDLE_SECONDS - 5, c.user.id))
        conn.commit()
    assert c.get("/me").status_code == 401


def test_login_next_stays_on_this_site(app):
    user = access_testing.make_user("chat_user")
    for nxt, want in [("/forecast?db=staging", "/forecast?db=staging"), ("//evil.example", "/chat"),
                      ("https://evil.example", "/chat"), (None, "/chat")]:
        r = TestClient(app).post("/auth/login", json={"username": user.username,
                                                      "password": access_testing.PASSWORD, "next": nxt})
        assert r.json()["next"] == want


def test_cookie_is_httponly_and_lax(app):
    user = access_testing.make_user("chat_user")
    r = TestClient(app).post("/auth/login", json={"username": user.username, "password": access_testing.PASSWORD})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie


# ── user admin ─────────────────────────────────────────────────────────────

def test_admin_creates_and_edits_a_user(app):
    c = client_for(app, "admin")
    r = c.post("/admin/users", json={"username": "gm_ec", "password": "long-enough-1", "role": "forecast_viewer",
                                     "estates": ["ec", "eb"]})
    assert r.status_code == 200 and r.json()["estates"] == ["EB", "EC"]
    uid = r.json()["id"]
    r = c.patch(f"/admin/users/{uid}", json={"role": "chat_user", "estates": ["EC"]})
    assert r.json()["role"] == "chat_user" and r.json()["estates"] == ["EC"]
    r = c.patch(f"/admin/users/{uid}", json={"every_estate": True})
    assert r.json()["estates"] is None
    assert c.post("/admin/users", json={"username": "gm_ec", "password": "long-enough-1",
                                        "role": "chat_user"}).status_code == 400
    assert c.post("/admin/users", json={"username": "x2", "password": "short",
                                        "role": "chat_user"}).status_code == 400


def test_admins_always_see_every_estate():
    u = access.create_user("adm_scoped", "long-enough-1", "admin", estates=["EC"])
    assert u.estates is None


def test_the_last_admin_cannot_be_removed(tmp_path):
    old = access._DB_PATH
    access.use_db(tmp_path / "solo.db")
    try:
        only = access.create_user("solo", "long-enough-1", "admin")
        with pytest.raises(access.AccessError):
            access.update_user(only.id, role="chat_user")
        with pytest.raises(access.AccessError):
            access.update_user(only.id, active=False)
    finally:
        access.use_db(old)


# ── chat sessions belong to their account ──────────────────────────────────

def test_chats_are_private_to_their_account(app):
    import chat_history
    a = client_for(app, "chat_user")
    b = client_for(app, "chat_user")
    adm = client_for(app, "admin")
    with access.acting_as(a.user):
        sid = chat_history.ensure_session(None, "a's question")
        chat_history.add_turn(sid, "a's question", "an answer", route="chat")
    assert any(s["id"] == sid for s in a.get("/chat/sessions").json()["sessions"])
    assert not any(s["id"] == sid for s in b.get("/chat/sessions").json()["sessions"])
    assert b.get(f"/chat/sessions/{sid}").status_code == 404
    assert b.patch(f"/chat/sessions/{sid}", json={"title": "mine now"}).status_code == 404
    assert b.delete(f"/chat/sessions/{sid}").status_code == 404
    assert b.post("/chat/message", json={"message": "hi", "session_id": sid}).status_code == 404
    assert a.get(f"/chat/sessions/{sid}").status_code == 200
    assert adm.get(f"/chat/sessions/{sid}").status_code == 200
    a.delete(f"/chat/sessions/{sid}")


# ── estate scope: SQL ──────────────────────────────────────────────────────

def _staging():
    import data_sources
    return data_sources.get(data_sources.STAGING)


def test_restrict_staging_wraps_every_keyed_table():
    src = _staging()
    sql = ("SELECT e.NAME1, SUM(o.ZMASAK) FROM OPH o JOIN EST e ON e.WERKS = o.WERKS "
           "JOIN ATD a ON a.EMPNR = o.EMPNR GROUP BY e.NAME1")
    out = sql_scope.restrict_staging(sql, ["EC"], src.entities)
    assert "FROM dbo.OPH WHERE WERKS IN ('00EC')) AS o" in out
    assert "FROM dbo.EST WHERE ESTNR IN ('EC')) AS e" in out
    assert "FROM dbo.ATD WHERE PRFNR IN ('ESTATE C')) AS a" in out


def test_restrict_staging_keeps_unaliased_names_and_ctes():
    src = _staging()
    sql = ("WITH t AS (SELECT WERKS, SUM(ZMASAK) AS b FROM OPH GROUP BY WERKS) "
           "SELECT t.b, OVT.NHOUR FROM t JOIN OVT ON OVT.PRFNR = 'ESTATE C' JOIN ACT ON 1 = 1")
    out = sql_scope.restrict_staging(sql, ["EB", "EC"], src.entities)
    assert "AS OVT" in out and "PRFNR IN ('ESTATE B', 'ESTATE C')" in out
    assert "FROM t JOIN" in out          # the CTE is not wrapped
    assert "JOIN ACT ON" in out          # a lookup with no estate is left alone


@pytest.mark.parametrize("sql", [
    "SELECT * FROM SOME_OTHER_TABLE",
    "SELECT * FROM otherdb.dbo.OPH",
    "SELECT * FROM sys.tables",
    "SELEC nonsense ((",
])
def test_restrict_staging_refuses_what_it_cannot_scope(sql):
    with pytest.raises(sql_scope.ScopeError):
        sql_scope.restrict_staging(sql, ["EC"], _staging().entities)


def test_scope_sql_leaves_full_access_alone():
    src = _staging()
    with access.acting_as(access.User(9, "a", "a", "chat_user", None)):
        assert sql_scope.scope_sql("SELECT * FROM OPH", src) == "SELECT * FROM OPH"
    with access.acting_as(access.User(9, "a", "a", "chat_user", ("EC",))):
        assert "00EC" in sql_scope.scope_sql("SELECT * FROM OPH", src)


def test_chat_scope_on_live_keeps_the_accounts_engines():
    import chat_router
    import data_sources
    k3 = access.User(5, "k3m", "k3m", "chat_user", ("K3",))
    with access.acting_as(k3), data_sources.use(data_sources.LIVE):
        ids, _, _ = chat_router._resolve_scope("total ripe bunches per estate", [])
        assert ids == ["k3"]
        ids, _, _ = chat_router._resolve_scope("compare BA against the other estates", [])
        assert ids == ["k3"]
        assert chat_router._denied_estates("ripe bunches in BA last month", data_sources.get("live")) == ["BA"]
        assert chat_router._denied_estates("ripe bunches in K3", data_sources.get("live")) == []


def test_chat_scope_on_staging_and_the_sql_that_runs(monkeypatch):
    import chat_router
    import data_sources
    if not data_sources.get(data_sources.STAGING).available:
        pytest.skip("staging database not configured")
    ec = access.User(6, "ecm", "ecm", "chat_user", ("EC",))
    ran = []
    monkeypatch.setattr(chat_router, "_execute_safe",
                        lambda sql, max_rows, eng, dialect: (ran.append(sql) or (["x"], [{"x": 1}], None)))
    with access.acting_as(ec), data_sources.use(data_sources.STAGING):
        ids, codes, q = chat_router._resolve_scope("ripe bunches per estate last month", [])
        assert codes == ["EC"] and "Estate C" in q
        chat_router._execute_multi("SELECT WERKS, SUM(ZMASAK) FROM OPH GROUP BY WERKS", ids)
        assert "WERKS IN ('00EC')" in ran[-1]
        res = chat_router._execute_multi("SELECT * FROM UNKNOWN_TABLE", ids)
        assert all(err for _, _, err in res.values())
        assert chat_router._denied_estates("ripe bunches in Estate B", data_sources.get("staging")) == ["Estate B (EB)"]


def test_chat_refuses_an_estate_outside_the_account(app):
    c = client_for(app, "chat_user", ["K3"])
    r = c.post("/chat/message", json={"message": "total ripe bunches in BA last month", "database": "live"})
    body = r.json()
    assert body["error_type"] == "no_access" and "BA" in body["answer"]
    c.delete(f"/chat/sessions/{body['session_id']}")


def test_chat_user_gets_no_forecast(app):
    c = client_for(app, "chat_user")
    r = c.post("/chat/message", json={"message": "what is the production forecast for the next 3 months?"})
    body = r.json()
    assert body["error_type"] == "no_access" and "forecast" in body["answer"].lower()
    c.delete(f"/chat/sessions/{body['session_id']}")


def test_chat_databases_follow_the_account(app):
    import data_sources
    if not data_sources.get(data_sources.STAGING).available:
        pytest.skip("staging database not configured")
    body = client_for(app, "chat_user", ["EC"]).get("/chat/databases").json()
    dbs = {d["key"]: d for d in body["databases"]}
    assert not dbs["live"]["available"] and dbs["staging"]["available"]
    assert dbs["staging"]["estates"] == ["Estate C (EC)"] and body["default"] == "staging"


def test_database_without_the_accounts_estates_is_refused(app):
    c = client_for(app, "chat_user", ["EC"])
    r = c.post("/chat/message", json={"message": "total ripe bunches", "database": "live"})
    assert r.status_code == 403


# ── estate scope: forecast ─────────────────────────────────────────────────

def _fake_payload(estate="all", refresh=False, horizon=3, source="staging"):
    return {"series_label": estate.upper(), "history": [], "forecast": [],
            "scope": {"estates": [{"id": e, "label": e.upper(), "modeled": True} for e in ("ea", "eb", "ec")]}}


def test_scoped_payload_replaces_the_group_and_drops_other_tiles(monkeypatch):
    import forecast_router
    monkeypatch.setattr(forecast_router, "page_payload", _fake_payload)
    with access.acting_as(access.User(7, "g", "g", "forecast_viewer", ("EC",))):
        data = forecast_router.scoped_payload("all", 3, "staging")
        assert data["series_label"] == "EC" and data["scope"]["group_allowed"] is False
        assert [e["id"] for e in data["scope"]["estates"]] == ["ec"]
        with pytest.raises(PermissionError):
            forecast_router.scoped_payload("eb", 3, "staging")
    with access.acting_as(access.User(8, "g", "g", "forecast_viewer", None)):
        data = forecast_router.scoped_payload("all", 3, "staging")
        assert data["series_label"] == "ALL" and len(data["scope"]["estates"]) == 3


def test_forecast_data_refuses_another_estate(app, monkeypatch):
    import forecast_router
    monkeypatch.setattr(forecast_router, "page_payload", _fake_payload)
    c = client_for(app, "forecast_viewer", ["EC"])
    assert c.get("/forecast/data?source=staging&estate=eb").status_code == 403
    r = c.get("/forecast/data?source=staging&estate=all")
    assert r.status_code == 200 and r.json()["scope"]["served_estate"] == "ec"


def test_chat_forecast_scope_follows_the_account():
    import chat_forecast
    with access.acting_as(access.User(7, "g", "g", "forecast_viewer", ("EC",))):
        sc = chat_forecast.scope("what is the outlook?", [], "staging")
        assert sc["estates"] == ["ec"]
        sc = chat_forecast.scope("forecast for EB next 3 months", [], "staging")
        assert sc["estates"] == [] and sc["denied"] == ["eb"]
        sc = chat_forecast.scope("forecast for every estate", [], "staging")
        assert sc["estates"] == ["ec"]
    with access.acting_as(access.User(8, "g", "g", "forecast_viewer", None)):
        assert chat_forecast.scope("what is the outlook?", [], "staging")["estates"] == ["all"]
