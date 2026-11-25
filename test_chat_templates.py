"""Saved report templates in the chat (buildplan_access_reports.md Part C).

The matching uses the real local embedding model (no network, no LLM); the
template store is a temporary file and SQL runs are faked, so no database is
needed. The chat requests never reach the model: every message here is decided
by chat_reports before the intent router.
"""
from datetime import date

import pytest
from fastapi.testclient import TestClient

import access
import access_testing
import chat_reports
import reports

HARVEST_SQL = ("SELECT o.oph_division_code AS division, SUM(o.bunches_total) AS bunches FROM t_oph o "
               "WHERE (o.oph_is_deleted = 0 OR o.oph_is_deleted IS NULL) "
               "AND o.oph_created_date >= CAST(:date_from AS DATE) AND o.oph_created_date < CAST(:date_to_next AS DATE) "
               "GROUP BY o.oph_division_code")
DAILY_SQL = HARVEST_SQL.replace("o.oph_division_code AS division", "o.oph_created_date AS date, o.oph_block_code AS block") \
    .replace("GROUP BY o.oph_division_code", "GROUP BY o.oph_created_date, o.oph_block_code")
EMP_SQL = "SELECT e.employee_code AS code, e.employee_name AS name FROM m_employee e"
STG_SQL = ("SELECT e.NAME1 AS estate, SUM(t.w) / 1000.0 AS tonnes FROM (SELECT ESTNR, SPB, MAX(WB_QTY_TOTAL) AS w FROM FDN "
           "WHERE BUDAT >= CAST(:date_from AS DATE) AND BUDAT < CAST(:date_to_next AS DATE) GROUP BY ESTNR, SPB) t "
           "JOIN EST e ON e.ESTNR = t.ESTNR AND e.KDATE = '9999-12-31' GROUP BY e.NAME1")


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    old = reports._DB_PATH
    reports.use_db(tmp_path / "reports.db")
    chat_reports._index.clear()
    monkeypatch.setattr(reports, "latest_data_date", lambda source: date(2026, 11, 5))
    ids = {}
    for name, src, sql, desc, ex in [
        ("Harvest by division", "live", HARVEST_SQL, "Bunches per division for the period.",
         ["harvest per division last month", "panen per divisi bulan lalu"]),
        ("Daily harvest by block", "live", DAILY_SQL, "Bunches per block per day for the period.",
         ["daily harvest per block", "panen harian per blok"]),
        ("Employee directory", "live", EMP_SQL, "Every current employee (no period).",
         ["list of employees", "daftar karyawan"]),
        ("Tonnes delivered per day", "staging", STG_SQL, "Tonnes delivered to the mill per estate.",
         ["tonnes delivered per day", "tonase harian ke pabrik"]),
    ]:
        t = reports.create({"name": name, "source": src, "sql": sql, "description": desc, "example_questions": ex})
        reports.set_status(t["id"], "published")
        ids[name] = t["id"]
    draft = reports.create({"name": "Draft one", "source": "live", "sql": EMP_SQL + " ORDER BY 1",
                            "example_questions": ["secret draft report"]})
    ids["draft"] = draft["id"]
    yield ids
    reports.use_db(old)
    chat_reports._index.clear()


@pytest.fixture
def fake_runs(monkeypatch):
    ran = []

    def fake(engine, sql, params, dialect):
        ran.append((sql, dict(params)))
        return ["division", "bunches"], [{"division": "1", "bunches": 100}, {"division": "2", "bunches": 250}], None, False
    monkeypatch.setattr(reports, "_exec", fake)
    return ran


# ── matching ───────────────────────────────────────────────────────────────

def test_an_example_question_matches_strongly_and_unrelated_ones_do_not():
    best = chat_reports.match("harvest per division last month", "live")[0]
    assert best["template"]["name"] == "Harvest by division" and best["score"] >= chat_reports.STRONG
    for q in ("what was production last month", "hello there", "total ripe bunches in K3"):
        assert chat_reports.match(q, "live")[0]["score"] < chat_reports.NEAR, q


def test_indonesian_finds_the_right_template():
    assert chat_reports.match("laporan panen per divisi", "live")[0]["template"]["name"] == "Harvest by division"
    assert chat_reports.match("daftar karyawan", "live")[0]["template"]["name"] == "Employee directory"


def test_drafts_and_other_databases_are_never_offered():
    names = [m["template"]["name"] for m in chat_reports.match("secret draft report", "live")]
    assert "Draft one" not in names
    assert all(m["template"]["source"] == "staging" for m in chat_reports.match("tonnes", "staging"))


def test_the_index_follows_publishing(store):
    reports.set_status(store["Employee directory"], "draft")
    assert "Employee directory" not in [m["template"]["name"] for m in chat_reports.match("daftar karyawan", "live")]


# ── routing ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("message,kind,mode,first", [
    ("laporan panen per divisi", "card", "card", "Harvest by division"),
    ("show me the employee directory report", "card", "card", "Employee directory"),
    ("harvest per division last month", "card", "card", "Harvest by division"),
    ("What reports are there?", "card", "list", None),
    ("daftar laporan", "card", "list", None),
])
def test_route(message, kind, mode, first):
    r = chat_reports.route(message, [], "live")
    assert r and r["kind"] == kind and r["mode"] == mode
    if first:
        assert r["templates"][0]["name"] == first


@pytest.mark.parametrize("message", [
    "what was production last month",          # a data question nobody saved a report for
    "Give me a report of fertiliser usage",    # asks for a report that doesn't exist: the pipeline answers
    "what is the harvest forecast per division for the next 3 months",   # the forecast wins
    "hello",
])
def test_route_leaves_other_messages_alone(message):
    assert chat_reports.route(message, [], "live") is None


def test_two_close_templates_give_a_pick_list():
    r = chat_reports.route("give me the harvest report", [], "live")
    assert r["mode"] == "pick" and {t["name"] for t in r["templates"]} >= {"Harvest by division", "Daily harvest by block"}


def test_offer_buttons(store):
    tpl = reports.get(store["Harvest by division"])
    offer_turn = {"route": chat_reports.OFFER, "meta": {"template_id": tpl["id"], "question": "bunches by division?",
                                                        "indonesian": False}}
    r = chat_reports.route(chat_reports.option_run(tpl, False), [offer_turn], "live")
    assert r["kind"] == "card" and r["templates"][0]["id"] == tpl["id"]
    r = chat_reports.route(chat_reports.option_new(False), [offer_turn], "live")
    assert r == {"kind": "question", "question": "bunches by division?"}


def test_offer_needs_a_clear_winner(monkeypatch, store):
    tpl = reports.get(store["Harvest by division"])
    monkeypatch.setattr(chat_reports, "match", lambda m, s: [{"template": tpl, "score": 0.75},
                                                              {"template": tpl, "score": 0.50}])
    assert chat_reports.offer("x", "live")["id"] == tpl["id"]
    monkeypatch.setattr(chat_reports, "match", lambda m, s: [{"template": tpl, "score": 0.75},
                                                              {"template": tpl, "score": 0.74}])
    assert chat_reports.offer("x", "live") is None
    monkeypatch.setattr(chat_reports, "match", lambda m, s: [{"template": tpl, "score": 0.6}])
    assert chat_reports.offer("x", "live") is None


# ── periods and follow-ups ─────────────────────────────────────────────────

@pytest.mark.parametrize("text,want", [
    ("change to March", ("2026-03-01", "2026-03-31")),
    ("for september 2025", ("2025-09-01", "2025-09-30")),
    ("and december", ("2025-12-01", "2025-12-31")),          # no year: the last December with data
    ("last 3 months", ("2026-08-01", "2026-10-31")),
    ("3 bulan terakhir", ("2026-08-01", "2026-10-31")),
    ("bulan lalu", ("2026-10-01", "2026-10-31")),
    ("year to date", ("2026-01-01", "2026-11-05")),
    ("for 2025", ("2025-01-01", "2025-12-31")),
    ("from 2026-02-01 to 2026-02-15", ("2026-02-01", "2026-02-15")),
])
def test_parse_period(text, want):
    p = chat_reports.parse_period(text, "live")
    assert (p["from"], p["to"]) == want


def test_parse_period_ignores_may_as_a_verb():
    assert chat_reports.parse_period("may I see it again", "live") is None


def _result_turn(store, estates=None):
    return {"route": chat_reports.ROUTE, "rows": [{"division": "1", "bunches": 1}], "columns": ["division", "bunches"],
            "row_count": 1, "meta": {"template": {"id": store["Harvest by division"], "source": "live", "has_period": True,
                                                  "date_from": "2026-10-01", "date_to": "2026-10-31", "estates": estates}}}


@pytest.mark.parametrize("message,want", [
    ("same for K3", {"estates": ["K3"], "date_from": "2026-10-01"}),
    ("change to March", {"date_from": "2026-03-01", "date_to": "2026-03-31", "estates": None}),
    ("Same report for the last 3 months", {"date_from": "2026-08-01", "date_to": "2026-10-31"}),
    ("all estates", {"estates": None}),
])
def test_rerun(store, message, want):
    r = chat_reports.route(message, [_result_turn(store, estates=["BA"] if message == "all estates" else None)], "live")
    assert r["kind"] == "run"
    for k, v in want.items():
        assert r["params"][k] == v, (message, k, r["params"])


def test_a_new_question_after_a_report_is_not_a_rerun(store):
    assert chat_reports.rerun("what was the total harvest in K3 by month in 2025", _result_turn(store), "live") is None


def test_chart_that_after_a_report(store):
    r = chat_reports.route("chart that", [_result_turn(store)], "live")
    assert r["kind"] == "chart"


# ── the chat, end to end (no model, fake SQL) ──────────────────────────────

@pytest.fixture(scope="module")
def app():
    import dashboard_server
    return dashboard_server.app


def _client(app, role="chat_user", estates=None):
    c = TestClient(app)
    c.user = access_testing.sign_in(c, role, estates)
    return c


def _say(c, message, sid=None, action=None, db="live"):
    r = c.post("/chat/message", json={"message": message, "session_id": sid, "database": db, "action": action})
    assert r.status_code == 200, r.text
    return r.json()


def test_card_run_rerun_chart_and_reopen(app, store, fake_runs):
    c = _client(app)
    card = _say(c, "laporan panen per divisi bulan lalu")
    assert card["route"] == "report" and card["report"]["mode"] == "card"
    assert card["report"]["templates"][0]["name"] == "Harvest by division"
    assert card["report"]["preset"]["date_from"] == "2026-10-01"          # "bulan lalu" set on the card
    assert card["report"]["periods"]["latest_data"] == "2026-11-05"
    assert {e["code"] for e in card["report"]["estates"]} == {"BA", "K3"}
    sid = card["session_id"]

    res = _say(c, "Run “Harvest by division” · October 2026", sid, action={
        "type": "run_template", "template_id": store["Harvest by division"],
        "date_from": "2026-10-01", "date_to": "2026-10-31", "estates": None})
    assert res["route"] == "report" and res["row_count"] == 4 and res["columns"] == ["estate", "division", "bunches"]
    assert "**Harvest by division**" in res["answer"] and "October 2026" in res["answer"]
    assert "/chat/report-export?" in res["answer"] and res["chart"] is not None
    assert fake_runs[-1][1] == {"date_from": "2026-10-01", "date_to": "2026-10-31", "date_to_next": "2026-11-01"}
    assert res["suggestions"]

    again = _say(c, "same for K3", sid)
    assert again["route"] == "report" and again["estates_used"] == ["K3"]
    march = _say(c, "change to March", sid)
    assert "March 2026" in march["answer"] and march["estates_used"] == ["K3"]   # the estate carries
    chart = _say(c, "chart that", sid)
    assert chart["route"] == "report" and chart["chart"] is not None

    turns = c.get(f"/chat/sessions/{sid}").json()["turns"]
    assert turns[1]["meta"]["template"]["date_from"] == "2026-10-01"
    assert turns[0]["meta"]["report"]["mode"] == "card"
    c.delete(f"/chat/sessions/{sid}")


def test_runs_stay_in_the_accounts_estates(app, store, fake_runs):
    c = _client(app, estates=["K3"])
    action = {"type": "run_template", "template_id": store["Harvest by division"],
              "date_from": "2026-10-01", "date_to": "2026-10-31"}
    res = _say(c, "Run it", action=action)
    assert res["estates_used"] == ["K3"] and len(fake_runs) == 1
    card = _say(c, "laporan panen per divisi")
    assert [e["code"] for e in card["report"]["estates"]] == ["K3"]
    bad = _say(c, "Run it", action={**action, "estates": ["BA"]})
    assert bad["error_type"] in ("report_failed", "no_access")
    c.delete(f"/chat/sessions/{res['session_id']}")
    c.delete(f"/chat/sessions/{bad['session_id']}")


def test_drafts_and_the_other_database_cannot_be_run(app, store, fake_runs):
    c = _client(app)
    r = _say(c, "Run it", action={"type": "run_template", "template_id": store["draft"]})
    assert r["error_type"] == "report_failed" and not fake_runs
    r = _say(c, "Run it", action={"type": "run_template", "template_id": store["Tonnes delivered per day"],
                                  "date_from": "2026-10-01", "date_to": "2026-10-31"}, db="live")
    assert r["error_type"] == "report_failed" and "other database" in r["answer"]


def test_a_template_without_a_period_runs_without_dates(app, store, fake_runs):
    c = _client(app)
    r = _say(c, "Run it", action={"type": "run_template", "template_id": store["Employee directory"],
                                  "date_from": "2026-10-01", "date_to": "2026-10-31"})
    assert r["route"] == "report" and fake_runs[-1][1] == {}
    assert not r["suggestions"]                                      # no other periods to offer


def test_chat_export(app, store, fake_runs):
    c = _client(app)
    r = c.get(f"/chat/report-export?template_id={store['Harvest by division']}&date_from=2026-10-01&date_to=2026-10-31&format=xlsx")
    assert r.status_code == 200 and r.content[:2] == b"PK"
    r = c.get(f"/chat/report-export?template_id={store['Harvest by division']}&date_from=2026-10-01&date_to=2026-10-31&format=csv")
    assert r.status_code == 200 and "Harvest_by_division_2026-10-01_2026-10-31.csv" in r.headers["content-disposition"]
    assert c.get(f"/chat/report-export?template_id={store['draft']}").status_code == 404
    assert TestClient(app).get(f"/chat/report-export?template_id={store['draft']}").status_code == 401


def test_list_and_strong_card_offers_a_new_query(app, store):
    c = _client(app)
    lst = _say(c, "What reports are there?")
    assert lst["report"]["mode"] == "list" and len(lst["report"]["templates"]) == 3
    strong = _say(c, "harvest per division last month")
    assert strong["report"]["mode"] == "card" and strong["suggestions"] == ["Write a new query"]
    c.delete(f"/chat/sessions/{lst['session_id']}")
    c.delete(f"/chat/sessions/{strong['session_id']}")
