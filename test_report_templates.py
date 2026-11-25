"""Report templates (buildplan_access_reports.md Part A).

Unit checks need no database or LLM; the seed check at the end runs the seeded
templates on both real databases and is skipped where one is not configured.
"""
from datetime import date

import pytest
from fastapi.testclient import TestClient

import access
import access_testing
import data_sources
import reports


@pytest.fixture(autouse=True)
def _store(tmp_path):
    old = reports._DB_PATH
    reports.use_db(tmp_path / "reports.db")
    reports._latest_cache.clear()
    yield
    reports.use_db(old)


LIVE_SQL = ("SELECT o.oph_block_code AS block, SUM(o.bunches_total) AS bunches FROM t_oph o "
            "WHERE (o.oph_is_deleted = 0 OR o.oph_is_deleted IS NULL) "
            "AND o.oph_created_date >= CAST(:date_from AS DATE) AND o.oph_created_date < CAST(:date_to_next AS DATE) "
            "GROUP BY o.oph_block_code")


# ── parameters ─────────────────────────────────────────────────────────────

def test_parametrize_swaps_only_the_sample_dates():
    sql = ("SELECT * FROM OPH WHERE BUDAT >= '2026-10-01' AND BUDAT < '2026-11-01' "
           "AND KDATE = '9999-12-31' AND x <= '2026-10-31'")
    out, found = reports.parametrize(sql, "2026-10-01", "2026-10-31")
    assert "CAST(:date_from AS DATE)" in out and "CAST(:date_to_next AS DATE)" in out
    assert "CAST(:date_to AS DATE)" in out and "'9999-12-31'" in out
    assert {"literal": "9999-12-31", "param": None} in found
    assert reports.template_params(out) == ["date_from", "date_to", "date_to_next"]


def test_template_params_ignore_casts_and_strings():
    sql = "SELECT x::numeric, ':not_a_param' FROM t WHERE d >= CAST(:date_from AS DATE) AND d < CAST(:date_to AS DATE)"
    assert reports.template_params(sql) == ["date_from", "date_to"]


@pytest.mark.parametrize("bad", ["2026-01-01' OR 1=1 --", "yesterday", "2026-13-01", ""])
def test_bind_refuses_anything_but_a_date(bad):
    with pytest.raises(reports.TemplateError):
        reports.bind(bad, "2026-01-31")


def test_bind_checks_the_period():
    assert reports.bind("2026-10-01", "2026-10-31")["date_to_next"] == "2026-11-01"
    with pytest.raises(reports.TemplateError):
        reports.bind("2026-10-31", "2026-10-01")
    with pytest.raises(reports.TemplateError):
        reports.bind("2020-01-01", "2026-01-01")


@pytest.mark.parametrize("sql,problem", [
    ("DELETE FROM t_oph", "safe"),
    ("SELECT * FROM t WHERE d >= '{{DATE_FROM}}'", "placeholders"),
    ("SELECT * FROM t WHERE d >= :date_from AND e = :estate", "Unknown parameters"),
    ("SELECT * FROM t WHERE d >= CAST(:date_from AS DATE)", "only one end"),
])
def test_check_sql_problems(sql, problem):
    assert any(problem in p for p in reports.check_sql(sql, "live"))


def test_a_template_without_a_period_is_fine():
    assert reports.check_sql("SELECT block_state, COUNT(*) FROM m_block GROUP BY block_state", "live") == []
    assert not reports.has_period("SELECT 1")


# ── the store ──────────────────────────────────────────────────────────────

def _make(**kw):
    fields = {"name": "Blocks", "source": "live", "sql": LIVE_SQL, "description": "bunches per block"}
    fields.update(kw)
    return reports.create(fields)


def test_versions_and_status():
    t = _make()
    assert t["version"] == 1 and t["status"] == "draft" and t["has_period"]
    reports.set_status(t["id"], "published")
    t2 = reports.update(t["id"], {"description": "better words"})
    assert t2["version"] == 2 and t2["status"] == "published"      # wording only: stays published
    t3 = reports.update(t["id"], {"sql": LIVE_SQL + " ORDER BY 1"})
    assert t3["version"] == 3 and t3["status"] == "draft"          # new SQL: checks again
    assert [v["version"] for v in reports.versions(t["id"])] == [3, 2, 1]
    assert reports.get(t["id"], 1)["sql"] == LIVE_SQL


def test_names_are_unique_per_database_and_the_source_is_fixed():
    t = _make()
    with pytest.raises(reports.TemplateError):
        _make()
    _make(source="staging", sql="SELECT COUNT(*) AS n FROM BLK")
    with pytest.raises(reports.TemplateError):
        reports.update(t["id"], {"source": "staging"})


def test_deleted_templates_disappear():
    t = _make()
    reports.set_status(t["id"], "deleted")
    assert reports.list_templates("live") == []
    with pytest.raises(reports.TemplateError):
        reports.update(t["id"], {"name": "x"})


# ── periods ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("latest,month,three,ytd", [
    ("2026-11-05", ("2026-10-01", "2026-10-31"), ("2026-08-01", "2026-10-31"), ("2026-01-01", "2026-11-05")),
    ("2026-10-31", ("2026-10-01", "2026-10-31"), ("2026-08-01", "2026-10-31"), ("2026-01-01", "2026-10-31")),
    ("2026-03-12", ("2026-02-01", "2026-02-28"), ("2025-12-01", "2026-02-28"), ("2026-01-01", "2026-03-12")),
])
def test_periods_follow_the_latest_data(monkeypatch, latest, month, three, ytd):
    monkeypatch.setattr(reports, "latest_data_date", lambda source: date.fromisoformat(latest))
    p = reports.periods("live")["periods"]
    assert (p["latest_month"]["from"], p["latest_month"]["to"]) == month
    assert (p["last_3_months"]["from"], p["last_3_months"]["to"]) == three
    assert (p["ytd"]["from"], p["ytd"]["to"]) == ytd


# ── running: bound parameters, the account's estates ───────────────────────

def _capture(monkeypatch):
    ran = []

    def fake(engine, sql, params, dialect):
        ran.append((sql, dict(params)))
        return ["x"], [{"x": 1}], None, False
    monkeypatch.setattr(reports, "_exec", fake)
    return ran


def test_runs_bind_the_period(monkeypatch):
    ran = _capture(monkeypatch)
    out = reports.run_sql(LIVE_SQL, "live", "2026-05-01", "2026-05-31")
    sql, params = ran[0]
    assert ":date_from" in sql and "2026-05-01" not in sql
    assert params == {"date_from": "2026-05-01", "date_to": "2026-05-31", "date_to_next": "2026-06-01"}
    assert out["estates_used"] == ["BA", "K3"] and out["columns"] == ["estate", "x"]


def test_live_runs_only_on_the_accounts_estates(monkeypatch):
    ran = _capture(monkeypatch)
    with access.acting_as(access.User(1, "k", "k", "report_admin", ("K3",))):
        out = reports.run_sql(LIVE_SQL, "live", "2026-05-01", "2026-05-31")
        assert out["estates_used"] == ["K3"] and len(ran) == 1
        with pytest.raises(reports.TemplateError):
            reports.run_sql(LIVE_SQL, "live", "2026-05-01", "2026-05-31", ["BA"])


def test_staging_runs_are_narrowed_in_the_sql(monkeypatch):
    if not data_sources.get("staging").available:
        pytest.skip("staging database not configured")
    ran = _capture(monkeypatch)
    sql = "SELECT WERKS, SUM(ZMASAK) AS b FROM OPH WHERE BUDAT >= CAST(:date_from AS DATE) AND BUDAT < CAST(:date_to_next AS DATE) GROUP BY WERKS"
    reports.run_sql(sql, "staging", "2026-10-01", "2026-10-31")
    assert ran[-1][0] == sql                                   # every estate: unchanged
    reports.run_sql(sql, "staging", "2026-10-01", "2026-10-31", ["EC", "EB"])
    assert "WERKS IN ('00EB', '00EC')" in ran[-1][0]
    with access.acting_as(access.User(1, "e", "e", "report_admin", ("EC",))):
        reports.run_sql(sql, "staging", "2026-10-01", "2026-10-31")
        assert "WERKS IN ('00EC')" in ran[-1][0]
        with pytest.raises(reports.TemplateError):
            reports.run_sql(sql, "staging", "2026-10-01", "2026-10-31", ["EA"])


def test_publish_gate_blocks_a_data_rule_break(monkeypatch):
    monkeypatch.setattr(reports, "latest_data_date", lambda source: date(2026, 6, 14))
    _capture(monkeypatch)
    bad = LIVE_SQL.replace("oph_created_date", "oph_approved_date")
    t = _make(sql=bad)
    gate = reports.publish_checks(t["id"])
    assert not gate["ok"] and any(c["check"] == "It follows the data rules" and not c["ok"] for c in gate["checks"])
    with pytest.raises(reports.TemplateError):
        reports.publish(t["id"])
    good = _make(name="Good")
    assert reports.publish(good["id"])["status"] == "published"


# ── the HTTP API ───────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def app():
    import dashboard_server
    return dashboard_server.app


def test_report_admin_builds_and_chat_user_cannot(app, monkeypatch):
    monkeypatch.setattr(reports, "latest_data_date", lambda source: date(2026, 6, 14))
    _capture(monkeypatch)
    admin = TestClient(app)
    access_testing.sign_in(admin, "report_admin")
    r = admin.post("/report/templates", json={"name": "Blocks", "source": "live", "sql": LIVE_SQL})
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    assert admin.post(f"/report/templates/{tid}/publish").json()["status"] == "published"
    r = admin.post(f"/report/templates/{tid}/run", json={"date_from": "2026-05-01", "date_to": "2026-05-31"})
    assert r.status_code == 200 and r.json()["row_count"] == 2
    r = admin.get(f"/report/templates/{tid}/export?format=csv&date_from=2026-05-01&date_to=2026-05-31")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert 'filename="Blocks_2026-05-01_2026-05-31.csv"' in r.headers["content-disposition"]
    r = admin.get(f"/report/templates/{tid}/export?format=xlsx&date_from=2026-05-01&date_to=2026-05-31")
    assert r.status_code == 200 and r.content[:2] == b"PK"
    assert admin.post("/report/templates", json={"name": "Bad", "source": "live",
                                                 "sql": "SELECT * FROM t WHERE d >= :date_from"}).status_code == 400
    chat = TestClient(app)
    access_testing.sign_in(chat, "chat_user")
    assert chat.get("/report/templates").status_code == 403
    assert chat.post(f"/report/templates/{tid}/run", json={}).status_code == 403


def test_the_old_raw_sql_endpoints_are_gone(app):
    c = TestClient(app)
    access_testing.sign_in(c, "admin")
    for path in ("/report/run-saved", "/report/preset", "/report/migrate-templates", "/report/normalize-template"):
        assert c.post(path, json={"sql": "SELECT 1", "name": "x"}).status_code in (404, 405), path


def test_old_template_placeholders_convert():
    import migrate_old_templates as m
    out = m.convert("SELECT 1 FROM t WHERE d BETWEEN '{{DATE_FROM}}' AND '{{DATE_TO}}' AND g = '{{GRANULARITY}}'")
    assert out == "SELECT 1 FROM t WHERE d BETWEEN CAST(:date_from AS DATE) AND CAST(:date_to AS DATE) AND g = 'month'"
    assert m.convert("x >= :start_date AND x <= :end_date") == "x >= CAST(:date_from AS DATE) AND x <= CAST(:date_to AS DATE)"


# ── the seeds, on the real databases ───────────────────────────────────────

@pytest.mark.parametrize("source", ["live", "staging"])
def test_seeded_templates_pass_the_publish_checks(source):
    if not data_sources.get(source).available:
        pytest.skip(f"{source} database not configured")
    import report_seed
    rows = report_seed.seed(publish=True, sources=(source,))
    assert rows and all(r["result"] == "published" for r in rows), rows
