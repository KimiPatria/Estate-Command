"""
Report templates: SQL with interchangeable dates (buildplan_access_reports.md Part A).

A template belongs to one database (live or staging: the tables differ) and
reads its period from bound parameters only:

    CAST(:date_from AS DATE)      first day of the period
    CAST(:date_to AS DATE)        last day of the period
    CAST(:date_to_next AS DATE)   the day after it (for "< next day" bounds)

The builder asks the chat's SQL writer for a query over a concrete sample
period with literal dates, then parametrize() swaps those exact literals for
the parameters, so nothing is ever pasted into SQL at run time. Editing a
template makes a new version; old versions stay readable. Only a published
template is offered outside the report builder.

Runs go through the account's estate scope: on live by the engines it may
reach, on staging by sql_scope.restrict_staging (also how a run is narrowed
to the estates picked).
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Optional

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

import access
import data_sources
import sql_scope
from sql_validator import ensure_limit, validate

log = logging.getLogger("epms-report")

_DB_PATH = Path(os.getenv("REPORTS_DB_PATH", str(Path(__file__).parent / "reports.db")))

PARAMS = ("date_from", "date_to", "date_to_next")
PERIODS = {
    "latest_month": "Latest full month",
    "last_3_months": "Last 3 full months",
    "ytd": "Year to date",
}
STATUSES = ("draft", "published", "deleted")
MAX_ROWS = 5000

_BIND = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")
_DATE_LIT = re.compile(r"'(\d{4}-\d{2}-\d{2})'")


class TemplateError(ValueError):
    """A template request that cannot be done; the message says why."""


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
                CREATE TABLE IF NOT EXISTS report_templates (
                    id                TEXT NOT NULL,
                    version           INTEGER NOT NULL,
                    name              TEXT NOT NULL,
                    description       TEXT NOT NULL DEFAULT '',
                    example_questions TEXT NOT NULL DEFAULT '[]',
                    question          TEXT NOT NULL DEFAULT '',
                    source            TEXT NOT NULL,
                    sql               TEXT NOT NULL,
                    columns           TEXT NOT NULL DEFAULT '[]',
                    default_period    TEXT NOT NULL DEFAULT 'latest_month',
                    status            TEXT NOT NULL DEFAULT 'draft',
                    origin            TEXT NOT NULL DEFAULT 'builder',
                    owner             TEXT,
                    created_at        REAL NOT NULL,
                    updated_at        REAL NOT NULL,
                    published_at      REAL,
                    PRIMARY KEY (id, version)
                )""")
            conn.commit()
        _ready_for = _DB_PATH


def use_db(path) -> None:
    """Point the store at another file (tests)."""
    global _DB_PATH
    _DB_PATH = Path(path)
    init_db()


_FIELDS = ("name", "description", "example_questions", "question", "source", "sql", "columns",
           "default_period")


def _row(r) -> dict:
    d = dict(r)
    for k in ("example_questions", "columns"):
        try:
            d[k] = json.loads(d[k]) if d[k] else []
        except Exception:
            d[k] = []
    d["params"] = template_params(d["sql"])
    d["has_period"] = has_period(d["sql"])
    d["default_period_label"] = PERIODS.get(d["default_period"], d["default_period"]) if d["has_period"] else None
    return d


def _clean(fields: dict) -> dict:
    out = {}
    for k in _FIELDS:
        if k not in fields or fields[k] is None:
            continue
        v = fields[k]
        if k in ("example_questions", "columns"):
            v = [x for x in (v or []) if (str(x).strip() if not isinstance(x, dict) else True)]
            if k == "example_questions":
                v = [str(x).strip() for x in v][:8]
        elif isinstance(v, str):
            v = v.strip()
        out[k] = v
    if "name" in out and not out["name"]:
        raise TemplateError("A template needs a name.")
    if "source" in out and out["source"] not in data_sources.registry():
        raise TemplateError(f"Unknown database {out['source']!r}.")
    if "default_period" in out and out["default_period"] not in PERIODS:
        raise TemplateError(f"Unknown default period {out['default_period']!r}.")
    if "sql" in out:
        out["sql"] = out["sql"].rstrip().rstrip(";")
        if not out["sql"]:
            raise TemplateError("A template needs SQL.")
    return out


def _name_taken(conn, name: str, source: str, except_id: Optional[str] = None) -> bool:
    for r in conn.execute(
            "SELECT t.id FROM report_templates t JOIN (SELECT id, MAX(version) v FROM report_templates "
            "GROUP BY id) m ON m.id = t.id AND m.v = t.version "
            "WHERE t.status != 'deleted' AND t.source = ? AND t.name = ? COLLATE NOCASE", (source, name)):
        if r["id"] != except_id:
            return True
    return False


def create(fields: dict, *, origin: str = "builder") -> dict:
    init_db()
    f = _clean(fields)
    for k in ("name", "source", "sql"):
        if k not in f:
            raise TemplateError(f"A template needs {k}.")
    now = time.time()
    tid = uuid.uuid4().hex[:12]
    with _connect() as conn:
        if _name_taken(conn, f["name"], f["source"]):
            raise TemplateError(f"There is already a template called {f['name']!r} on this database.")
        conn.execute(
            "INSERT INTO report_templates (id, version, name, description, example_questions, question, source, "
            "sql, columns, default_period, status, origin, owner, created_at, updated_at) "
            "VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?)",
            (tid, f["name"], f.get("description", ""), json.dumps(f.get("example_questions", [])),
             f.get("question", ""), f["source"], f["sql"], json.dumps(f.get("columns", [])),
             f.get("default_period", "latest_month"), origin, access.owner_id(), now, now))
        conn.commit()
    log.info("[report] template created %s %r (%s)", tid, f["name"], f["source"])
    return get(tid)


def get(tid: str, version: Optional[int] = None) -> Optional[dict]:
    init_db()
    with _connect() as conn:
        if version is None:
            r = conn.execute("SELECT * FROM report_templates WHERE id = ? ORDER BY version DESC LIMIT 1",
                             (tid,)).fetchone()
        else:
            r = conn.execute("SELECT * FROM report_templates WHERE id = ? AND version = ?", (tid, version)).fetchone()
    return _row(r) if r else None


def versions(tid: str) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute("SELECT version, name, status, updated_at, owner FROM report_templates WHERE id = ? "
                            "ORDER BY version DESC", (tid,)).fetchall()
    return [dict(r) for r in rows]


def list_templates(source: Optional[str] = None, status: Optional[str] = None) -> list[dict]:
    init_db()
    q = ("SELECT t.* FROM report_templates t JOIN (SELECT id, MAX(version) v FROM report_templates GROUP BY id) m "
         "ON m.id = t.id AND m.v = t.version WHERE t.status != 'deleted'")
    args: list = []
    if source:
        q += " AND t.source = ?"
        args.append(source)
    if status:
        q += " AND t.status = ?"
        args.append(status)
    q += " ORDER BY t.status = 'published' DESC, t.updated_at DESC"
    with _connect() as conn:
        return [_row(r) for r in conn.execute(q, args).fetchall()]


def update(tid: str, fields: dict) -> dict:
    """A new version with the changes. A published template that changes SQL
    goes back to draft: it has to pass the publish checks again."""
    cur = get(tid)
    if not cur or cur["status"] == "deleted":
        raise TemplateError("No such template.")
    f = _clean(fields)
    if "source" in f and f["source"] != cur["source"]:
        raise TemplateError("A template's database can't change; duplicate it to the other database instead.")
    new = {k: cur[k] for k in _FIELDS}
    new.update(f)
    if not any(new[k] != cur[k] for k in _FIELDS):
        return cur
    status = cur["status"]
    if new["sql"] != cur["sql"] and status == "published":
        status = "draft"
    now = time.time()
    with _connect() as conn:
        if new["name"] != cur["name"] and _name_taken(conn, new["name"], cur["source"], except_id=tid):
            raise TemplateError(f"There is already a template called {new['name']!r} on this database.")
        conn.execute(
            "INSERT INTO report_templates (id, version, name, description, example_questions, question, source, "
            "sql, columns, default_period, status, origin, owner, created_at, updated_at, published_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (tid, cur["version"] + 1, new["name"], new["description"], json.dumps(new["example_questions"]),
             new["question"], cur["source"], new["sql"], json.dumps(new["columns"]), new["default_period"],
             status, cur["origin"], access.owner_id() or cur["owner"], cur["created_at"], now,
             cur["published_at"] if status == "published" else None))
        conn.commit()
    return get(tid)


def set_status(tid: str, status: str) -> dict:
    """Publish, unpublish or delete (soft) the latest version, in place."""
    if status not in STATUSES:
        raise TemplateError(f"Unknown status {status!r}.")
    cur = get(tid)
    if not cur or cur["status"] == "deleted":
        raise TemplateError("No such template.")
    with _connect() as conn:
        conn.execute("UPDATE report_templates SET status = ?, updated_at = ?, published_at = ? "
                     "WHERE id = ? AND version = ?",
                     (status, time.time(), time.time() if status == "published" else None, tid, cur["version"]))
        conn.commit()
    log.info("[report] template %s %s -> %s", tid, cur["name"], status)
    return get(tid)


# ── parameters ─────────────────────────────────────────────────────────────

def template_params(sql: str) -> list[str]:
    return sorted({m.group(1) for m in _BIND.finditer(_strip_strings(sql or ""))})


def _strip_strings(sql: str) -> str:
    return re.sub(r"'(?:[^']|'')*'", "''", sql)


def parametrize(sql: str, date_from: str, date_to: str) -> tuple[str, list[dict]]:
    """Swap the sample period's literal dates for the parameters.

    Returns (template_sql, replacements). Only the exact sample dates are
    swapped: date_from, date_to, and the day after date_to (an exclusive upper
    bound). Any other date literal is left alone and reported, because it may
    be a fixed date the report means (a planting cut-off) or a bound the writer
    put somewhere else."""
    d_from, d_to = _iso(date_from), _iso(date_to)
    swap = {d_from.isoformat(): "date_from", d_to.isoformat(): "date_to",
            (d_to + timedelta(days=1)).isoformat(): "date_to_next"}
    found: list[dict] = []

    def sub(m):
        lit = m.group(1)
        if lit in swap:
            found.append({"literal": lit, "param": swap[lit]})
            return f"CAST(:{swap[lit]} AS DATE)"
        found.append({"literal": lit, "param": None})
        return m.group(0)

    return _DATE_LIT.sub(sub, sql), found


def _iso(value) -> date:
    if isinstance(value, date):
        return value
    text_ = str(value or "").strip()
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text_):
            raise ValueError
        return date.fromisoformat(text_)
    except ValueError:
        raise TemplateError(f"{text_[:40]!r} is not a date (YYYY-MM-DD).")


def bind(date_from, date_to) -> dict:
    d_from, d_to = _iso(date_from), _iso(date_to)
    if d_to < d_from:
        raise TemplateError("The period ends before it starts.")
    if (d_to - d_from).days > 3 * 366:
        raise TemplateError("A period can be at most three years.")
    return {"date_from": d_from.isoformat(), "date_to": d_to.isoformat(),
            "date_to_next": (d_to + timedelta(days=1)).isoformat()}


def check_sql(sql: str, source: str) -> list[str]:
    """Problems that stop a template from being saved or run, in plain words."""
    problems = []
    src = data_sources.get(source)
    ok, reason = validate(sql, src.dialect)
    if not ok:
        problems.append(f"The SQL is not a safe read-only query: {reason}")
    if "{{" in sql:
        problems.append("The SQL still has {{...}} placeholders; use :date_from and :date_to.")
    used = template_params(sql)
    extra = [p for p in used if p not in PARAMS]
    if extra:
        problems.append("Unknown parameters: " + ", ".join(":" + p for p in extra)
                        + ". Only :date_from, :date_to and :date_to_next are filled in.")
    # A template either has a period (both ends) or none at all (a block list,
    # an employee directory); half a period is a mistake.
    has_from, has_to = "date_from" in used, bool({"date_to", "date_to_next"} & set(used))
    if has_from != has_to:
        problems.append("The SQL uses only one end of the period: it needs both :date_from and :date_to "
                        "(or :date_to_next).")
    return problems


def has_period(sql: str) -> bool:
    return "date_from" in template_params(sql)


# ── periods ────────────────────────────────────────────────────────────────

_latest_cache: dict[str, tuple[float, Optional[str]]] = {}
_LIVE_LATEST = "SELECT MAX(oph_created_date) FROM t_oph WHERE oph_is_deleted = 0 OR oph_is_deleted IS NULL"


def latest_data_date(source: str) -> Optional[date]:
    """The last day with harvest data on this database (cached 30 minutes).
    Live: the latest of the estates the account may see."""
    src = data_sources.get(source)
    key = source
    if not src.entities:
        key = source + ":" + ",".join(sql_scope.live_scope_ids(src.scopes, src.scope_order))
    hit = _latest_cache.get(key)
    if hit and time.monotonic() - hit[0] < 1800:
        return _iso(hit[1]) if hit[1] else None
    value: Optional[str] = None
    try:
        if src.entities:
            value = src.data_through()
        else:
            got = []
            for eid in sql_scope.live_scope_ids(src.scopes, src.scope_order):
                with src.scopes[eid]["engine"].connect() as conn:
                    v = conn.execute(text(_LIVE_LATEST)).scalar()
                if v:
                    got.append(str(v)[:10])
            value = max(got) if got else None
    except Exception as exc:
        log.warning("[report] latest data date for %s failed: %s", source, exc)
    _latest_cache[key] = (time.monotonic(), value)
    return _iso(value) if value else None


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _prev_month_end(d: date) -> date:
    return _month_start(d) - timedelta(days=1)


def periods(source: str) -> dict:
    """The quick periods, resolved against the latest data, never against today."""
    latest = latest_data_date(source) or date.today()
    nxt = latest + timedelta(days=1)
    full_end = latest if nxt.day == 1 else _prev_month_end(latest)
    m1 = _month_start(full_end)
    m3 = _month_start(_month_start(_month_start(full_end) - timedelta(days=1)) - timedelta(days=1))
    out = {
        "latest_month": {"from": m1.isoformat(), "to": full_end.isoformat()},
        "last_3_months": {"from": m3.isoformat(), "to": full_end.isoformat()},
        "ytd": {"from": date(latest.year, 1, 1).isoformat(), "to": latest.isoformat()},
    }
    for k, v in out.items():
        v["label"] = PERIODS[k]
    return {"latest_data": latest.isoformat(), "periods": out}


# ── running ────────────────────────────────────────────────────────────────

def _coerce(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()[:19]
    if isinstance(v, (memoryview, bytes, bytearray)):
        return None
    return v


def _exec(engine, sql: str, params: dict, dialect: str) -> tuple[list[str], list[dict], Optional[str], bool]:
    try:
        limited = ensure_limit(sql, MAX_ROWS + 1, dialect)
        with engine.connect() as conn:
            res = conn.execute(text(limited), params)
            cols = list(res.keys())
            rows = [{k: _coerce(v) for k, v in dict(r._mapping).items()} for r in res.fetchmany(MAX_ROWS + 1)]
        truncated = len(rows) > MAX_ROWS
        return cols, rows[:MAX_ROWS], None, truncated
    except SQLAlchemyError as exc:
        err = str(exc.orig) if getattr(exc, "orig", None) else str(exc)
        return [], [], err.split("\n")[0][:400], False
    except Exception as exc:
        return [], [], str(exc)[:400], False


def estate_choices(source: str) -> list[dict]:
    """[{"code", "label"}] the account may run a report for on this database."""
    src = data_sources.get(source)
    if src.entities:
        return [{"code": c, "label": src.entities[c]["label"]} for c in sql_scope.staging_codes(src.entities)]
    return [{"code": src.scopes[e]["label"], "label": src.scopes[e]["label"]}
            for e in sql_scope.live_scope_ids(src.scopes, src.scope_order)]


def run_sql(sql: str, source: str, date_from, date_to, estates: Optional[list[str]] = None) -> dict:
    """Run template SQL for a period on the account's estates (narrowed to
    `estates`, codes such as EC or K3, when given).

    {"columns", "rows", "row_count", "truncated", "estates_used", "estates_failed", "error", "params"}"""
    src = data_sources.get(source)
    if not src.available:
        raise TemplateError(f"The {src.label} database is not configured on this server.")
    problems = check_sql(sql, source)
    if problems:
        raise TemplateError(" ".join(problems))
    params = bind(date_from, date_to) if has_period(sql) else {}
    allowed = [e["code"] for e in estate_choices(source)]
    if not allowed:
        raise TemplateError(f"Your account has no estate on {src.label}.")
    want = [c.upper() for c in estates] if estates else allowed
    chosen = [c for c in allowed if c in want]
    refused = [c for c in want if c not in allowed]
    if refused:
        raise TemplateError(f"Your account doesn't include {', '.join(refused)}.")
    if not chosen:
        raise TemplateError("Pick at least one estate.")
    out = {"columns": [], "rows": [], "row_count": 0, "truncated": False, "estates_used": [],
           "estates_failed": [], "error": None, "params": params}

    if src.entities:
        run = sql
        if len(chosen) < len(src.entities):
            try:
                run = sql_scope.restrict_staging(sql, chosen, src.entities)
            except sql_scope.ScopeError as exc:
                raise TemplateError(str(exc))
        cols, rows, err, trunc = _exec(src.engine, run, params, src.dialect)
        out.update(columns=cols, rows=rows, row_count=len(rows), truncated=trunc, error=err)
        out["estates_used" if not err else "estates_failed"] = [src.entities[c]["label"] for c in chosen]
        return out

    label_to_id = {src.scopes[e]["label"]: e for e in src.scope_order}
    ids = [label_to_id[c] for c in chosen]
    with ThreadPoolExecutor(max_workers=len(ids)) as pool:
        results = dict(zip(ids, pool.map(lambda e: _exec(src.scopes[e]["engine"], sql, params, src.dialect), ids)))
    ok = [e for e in ids if not results[e][2]]
    failed = [e for e in ids if results[e][2]]
    out["estates_used"] = [src.scopes[e]["label"] for e in ok]
    out["estates_failed"] = [src.scopes[e]["label"] for e in failed]
    if not ok:
        out["error"] = results[ids[0]][2]
        return out
    multi = len(ids) > 1
    cols = list(results[ok[0]][0])
    rows: list[dict] = []
    for e in ok:
        label = src.scopes[e]["label"]
        rows.extend({**r, "estate": label} if multi and "estate" not in r else r for r in results[e][1])
    if multi and "estate" not in cols:
        cols = ["estate"] + cols
    out.update(columns=cols, rows=rows[:MAX_ROWS], row_count=min(len(rows), MAX_ROWS),
               truncated=len(rows) > MAX_ROWS or any(results[e][3] for e in ok))
    if failed:
        out["error"] = f"{', '.join(out['estates_failed'])} failed: {results[failed[0]][2]}"
    return out


def run_template(tid: str, date_from, date_to, estates: Optional[list[str]] = None,
                 version: Optional[int] = None) -> dict:
    tpl = get(tid, version)
    if not tpl or tpl["status"] == "deleted":
        raise TemplateError("No such template.")
    out = run_sql(tpl["sql"], tpl["source"], date_from, date_to, estates)
    out["template"] = {k: tpl[k] for k in ("id", "version", "name", "description", "source", "columns", "status")}
    return out


def publish_checks(tid: str) -> dict:
    """The publish gate: the SQL validates, uses the period, and runs without
    error on two different periods with the same columns both times."""
    tpl = get(tid)
    if not tpl or tpl["status"] == "deleted":
        raise TemplateError("No such template.")
    checks = []
    problems = check_sql(tpl["sql"], tpl["source"])
    dated = has_period(tpl["sql"])
    checks.append({"check": "The SQL is a safe read-only query" + (" that uses the period" if dated else ""),
                   "ok": not problems, "detail": " ".join(problems) or None})
    if not problems:
        # The chat's checks on valid SQL that gives wrong numbers: every table and
        # column exists, and the source's data rules (dates, deleted rows, fan-out).
        src = data_sources.get(tpl["source"])
        finding = None
        try:
            import sql_schema_check
            finding = sql_schema_check.check(tpl["sql"], src.dialect, src.id)
        except Exception as exc:
            log.info("[report] schema check skipped: %s", exc)
        if not finding and src.lint:
            finding = src.lint(tpl["sql"], tpl["question"] or tpl["name"])
        checks.append({"check": "It follows the data rules", "ok": not finding,
                       "detail": finding.split("\n")[0][:400] if finding else None})
        problems = [finding] if finding else []
    if not problems:
        p = periods(tpl["source"])["periods"]
        runs = []
        for key in (("latest_month", "last_3_months") if dated else ("latest_month",)):
            per = p[key]
            try:
                r = run_sql(tpl["sql"], tpl["source"], per["from"], per["to"])
            except TemplateError as exc:
                r = {"error": str(exc), "columns": [], "row_count": 0}
            runs.append(r)
            checks.append({"check": (f"Runs for {per['label'].lower()} ({per['from']} to {per['to']})"
                                     if dated else "Runs on this database"),
                           "ok": not r["error"],
                           "detail": r["error"] or f"{r['row_count']:,} rows"})
        if dated and all(not r["error"] for r in runs):
            same = runs[0]["columns"] == runs[1]["columns"]
            checks.append({"check": "Both periods return the same columns", "ok": same,
                           "detail": None if same else f"{runs[0]['columns']} vs {runs[1]['columns']}"})
    return {"ok": all(c["ok"] for c in checks), "checks": checks}


def publish(tid: str) -> dict:
    gate = publish_checks(tid)
    if not gate["ok"]:
        failed = next(c for c in gate["checks"] if not c["ok"])
        raise TemplateError(f"Not published: {failed['check'].lower()} failed. {failed['detail'] or ''}".strip())
    tpl = set_status(tid, "published")
    return {**tpl, "checks": gate["checks"]}


# ── export ─────────────────────────────────────────────────────────────────

def labels_for(tpl: dict, columns: list[str]) -> list[str]:
    names = {c.get("name"): c.get("label") for c in tpl.get("columns") or [] if isinstance(c, dict)}
    return [names.get(c) or c for c in columns]


def export_file(out: dict, fmt: str) -> tuple[bytes, str, str]:
    """(body, media type, file name) for a run_template() result, as CSV or Excel."""
    tpl = out["template"]
    d_from, d_to = out.get("params", {}).get("date_from"), out.get("params", {}).get("date_to")
    header = labels_for(tpl, out["columns"])
    stem = "".join(ch if ch.isalnum() else "_" for ch in tpl["name"]).strip("_")[:60] or "report"
    fname = f"{stem}_{d_from}_{d_to}.{fmt}" if d_from else f"{stem}.{fmt}"
    if fmt == "csv":
        return to_csv(out["columns"], header, out["rows"]), "text/csv; charset=utf-8", fname
    sub = ((f"{d_from} to {d_to} · " if d_from else "") + f"{', '.join(out['estates_used'])} · "
           f"{data_sources.get(tpl['source']).label} · {out['row_count']:,} rows"
           + (" (cut at the row limit)" if out["truncated"] else ""))
    return (to_xlsx(tpl["name"], sub, out["columns"], header, out["rows"]),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", fname)


def to_csv(columns: list[str], header: list[str], rows: list[dict]) -> bytes:
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    for r in rows:
        w.writerow(["" if r.get(c) is None else r.get(c) for c in columns])
    return ("﻿" + buf.getvalue()).encode("utf-8")       # BOM: Excel opens it as UTF-8


def to_xlsx(title: str, subtitle: str, columns: list[str], header: list[str], rows: list[dict]) -> bytes:
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    ws = wb.active
    ws.title = "Report"
    ws.append([title])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append([subtitle])
    ws.append([])
    ws.append(header)
    for cell in ws[4]:
        cell.font = Font(bold=True)
    for r in rows:
        ws.append([r.get(c) for c in columns])
    for i, h in enumerate(header, 1):
        width = max([len(str(h))] + [len(str(r.get(columns[i - 1]) or "")) for r in rows[:300]])
        ws.column_dimensions[get_column_letter(i)].width = min(48, max(9, width + 2))
    ws.freeze_panes = "A5"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
