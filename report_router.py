"""
Report builder — FastAPI router, mounted at /report (buildplan_access_reports.md Part A).

Every route here needs the report.build permission (access.RULES); the runs
are still limited to the account's estates (reports.run_sql).

  GET  /report/sources                       databases for the Database chip
  GET  /report/periods?source=               quick periods, from the latest data
  POST /report/generate                      question -> SQL (the chat's writer) -> template SQL + preview
  POST /report/preview                       run edited template SQL for a period
  GET  /report/templates?source=&status=     the templates
  POST /report/templates                     save a draft
  GET  /report/templates/{id}                one template, with its versions
  PATCH /report/templates/{id}               edit (a new version)
  POST /report/templates/{id}/check          the publish checks, without publishing
  POST /report/templates/{id}/publish        publish (only if the checks pass)
  POST /report/templates/{id}/unpublish      back to draft
  DELETE /report/templates/{id}              delete (soft)
  POST /report/templates/{id}/duplicate      the same report on the other database (SQL written again)
  POST /report/templates/{id}/run            run for a period and estates
  GET  /report/templates/{id}/export         the same, as CSV or Excel

The old endpoints that ran SQL sent by the browser (/run-saved), the
hardcoded presets (/preset) and the localStorage migration are gone; the
presets are seeded templates now (report_seed.py).
"""

import logging
import re
from datetime import date
from typing import Literal, Optional

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

import access
import chat_events
import data_sources
import reports
import sql_scope

log = logging.getLogger("epms-report")

router = APIRouter(prefix="/report", tags=["report"])


def _err(exc: Exception, status: int = 400) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": str(exc)})


def _src_or_400(source: str):
    try:
        src = data_sources.get(source)
    except KeyError:
        raise reports.TemplateError(f"Unknown database {source!r}.")
    if not src.available:
        raise reports.TemplateError(f"The {src.label} database is not configured on this server.")
    return src


# ── sources and periods ────────────────────────────────────────────────────

@router.get("/sources")
def report_sources():
    """Same shape as /forecast/sources, for theme.js's Database chip."""
    out = []
    for s in data_sources.registry().values():
        mine = sql_scope.allowed_labels(s) if s.available else []
        out.append({
            "id": s.id, "label": s.label, "description": s.description,
            "available": s.available and bool(mine),
            "reason": None if s.available and mine else (
                "Not configured on this server" if not s.available else "None of your account's estates are here"),
            "estates": reports.estate_choices(s.id) if s.available and mine else [],
        })
    usable = [s["id"] for s in out if s["available"]]
    return {"sources": out, "default": data_sources.LIVE if data_sources.LIVE in usable or not usable else usable[0]}


@router.get("/periods")
def report_periods(source: str = Query(default=data_sources.LIVE)):
    try:
        _src_or_400(source)
        return reports.periods(source)
    except reports.TemplateError as exc:
        return _err(exc)


# ── building ───────────────────────────────────────────────────────────────

class GenerateRequest(BaseModel):
    question: str
    source: str = data_sources.LIVE
    date_from: Optional[str] = None
    date_to: Optional[str] = None


def _write_sql(question: str, source: str, date_from: str, date_to: str) -> dict:
    """The chat's SQL writer (schema check, lint, corrections) for a concrete
    period with literal dates, then the dates swapped for parameters."""
    from chat_router import _merge_estates, generate_and_run
    from retrieval import retrieve_examples, retrieve_tables

    params = reports.bind(date_from, date_to)
    src = data_sources.get(source)
    with data_sources.use(source), chat_events.recording() as rec:
        if src.entities:
            estate_ids = list(src.scope_order)
            hint = src.scope_hint(sql_scope.staging_codes(src.entities)) if sql_scope.restricted_on(src) else None
        else:
            estate_ids = sql_scope.live_scope_ids(src.scopes, src.scope_order)
            hint = None
        period = (f"Period: from {params['date_from']} to {params['date_to']}, both days included. Write it with "
                  f"these literal dates exactly, as <date column> >= '{params['date_from']}' AND <date column> < "
                  f"'{params['date_to_next']}'. Do not use GETDATE(), CURRENT_DATE or any other relative date.")
        sql_question = "\n".join(x for x in (question, period, hint) if x)
        cards, _ = retrieve_tables(question, k=5)
        if not cards:
            return {"ok": False, "detail": "No table in this database fits that question. Try naming what to "
                                           "count (bunches, tonnes, attendance, work done...)."}
        try:
            examples = retrieve_examples(question, k=3)
        except Exception:
            examples = []
        res = generate_and_run(sql_question, question, cards, examples, None, estate_ids)
        steps = [{"label": s.get("label"), "status": s.get("status"), "detail": s.get("detail")}
                 for s in rec.summary()]
    if not res.sql:
        return {"ok": False, "detail": "No query could be written for that question.", "steps": steps}
    template_sql, replaced = reports.parametrize(res.sql, params["date_from"], params["date_to"])
    template_sql, uncapped = _drop_row_cap(template_sql, question)
    columns, rows = [], []
    if res.ran:
        with data_sources.use(source):
            columns, rows, _ = _merge_estates(res, estate_ids)
    return {
        "ok": res.ran,
        "detail": None if res.ran else "The query could not be run on this database.",
        "outcome": res.outcome,
        "sql": res.sql,
        "template_sql": template_sql,
        "replaced": replaced,
        "problems": reports.check_sql(template_sql, source),
        "columns": columns,
        "rows": rows[:200],
        "row_count": len(rows),
        "tables": [c.name for c in cards],
        "params": params,
        "steps": steps,
        "uncapped": uncapped,
    }


_TOP_N = re.compile(r"^(\s*SELECT\s+(?:DISTINCT\s+)?)TOP\s*\(?\s*(\d+)\s*\)?\s+", re.IGNORECASE)
_LIMIT_N = re.compile(r"\s+LIMIT\s+(\d+)\s*;?\s*$", re.IGNORECASE)
_ASKS_TOP = re.compile(r"\b(top|first|best|worst|highest|lowest|most|least|teratas|terbaik|terburuk|tertinggi|terendah)\b",
                       re.IGNORECASE)


def _drop_row_cap(sql: str, question: str) -> tuple[str, Optional[str]]:
    """The chat's writer caps answers (TOP 100 / LIMIT 100); a report holds every
    row. The cap goes unless the question asks for a ranking ("top 10 blocks")."""
    if _ASKS_TOP.search(question or ""):
        return sql, None
    m = _TOP_N.match(sql)
    if m:
        return sql[:m.start()] + m.group(1) + sql[m.end():], f"TOP {m.group(2)}"
    m = _LIMIT_N.search(sql)
    if m:
        return sql[:m.start()], f"LIMIT {m.group(1)}"
    return sql, None


@router.post("/generate")
def report_generate(req: GenerateRequest):
    question = (req.question or "").strip()
    if not question:
        return _err(reports.TemplateError("Write what the report should show."))
    from guardrails import apply_input_guardrails
    question = apply_input_guardrails(question, context="report")
    try:
        _src_or_400(req.source)
        if req.date_from and req.date_to:
            d_from, d_to = req.date_from, req.date_to
        else:
            p = reports.periods(req.source)["periods"]["latest_month"]
            d_from, d_to = p["from"], p["to"]
        out = _write_sql(question, req.source, d_from, d_to)
    except reports.TemplateError as exc:
        return _err(exc)
    log.info('[report/generate] %s "%s" -> %s', req.source, question[:100], out.get("outcome"))
    return out


class PreviewRequest(BaseModel):
    sql: str
    source: str = data_sources.LIVE
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    estates: Optional[list[str]] = None


@router.post("/preview")
def report_preview(req: PreviewRequest):
    try:
        _src_or_400(req.source)
        out = reports.run_sql(req.sql, req.source, req.date_from, req.date_to, req.estates)
    except reports.TemplateError as exc:
        return _err(exc)
    out["rows"] = out["rows"][:200]
    return out


# ── templates ──────────────────────────────────────────────────────────────

class TemplateFields(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    example_questions: Optional[list[str]] = None
    question: Optional[str] = None
    source: Optional[str] = None
    sql: Optional[str] = None
    columns: Optional[list[dict]] = None
    default_period: Optional[str] = None


@router.get("/templates")
def templates_list(source: Optional[str] = None, status: Optional[str] = None):
    return {"templates": reports.list_templates(source, status)}


@router.post("/templates")
def templates_create(req: TemplateFields):
    fields = req.model_dump(exclude_none=True)
    try:
        if fields.get("sql"):
            problems = reports.check_sql(fields["sql"], fields.get("source") or "")
            if problems:
                raise reports.TemplateError(" ".join(problems))
        return reports.create(fields)
    except (reports.TemplateError, KeyError) as exc:
        return _err(exc)


@router.get("/templates/{tid}")
def templates_get(tid: str, version: Optional[int] = None):
    tpl = reports.get(tid, version)
    if not tpl or tpl["status"] == "deleted":
        return _err(reports.TemplateError("No such template."), 404)
    return {**tpl, "versions": reports.versions(tid)}


@router.patch("/templates/{tid}")
def templates_update(tid: str, req: TemplateFields):
    fields = req.model_dump(exclude_none=True)
    try:
        cur = reports.get(tid)
        if fields.get("sql") and cur:
            problems = reports.check_sql(fields["sql"], cur["source"])
            if problems:
                raise reports.TemplateError(" ".join(problems))
        return reports.update(tid, fields)
    except reports.TemplateError as exc:
        return _err(exc, 404 if "No such" in str(exc) else 400)


@router.post("/templates/{tid}/check")
def templates_check(tid: str):
    try:
        return reports.publish_checks(tid)
    except reports.TemplateError as exc:
        return _err(exc, 404)


@router.post("/templates/{tid}/publish")
def templates_publish(tid: str):
    try:
        return reports.publish(tid)
    except reports.TemplateError as exc:
        return _err(exc, 404 if "No such" in str(exc) else 400)


@router.post("/templates/{tid}/unpublish")
def templates_unpublish(tid: str):
    try:
        return reports.set_status(tid, "draft")
    except reports.TemplateError as exc:
        return _err(exc, 404)


@router.delete("/templates/{tid}")
def templates_delete(tid: str):
    try:
        reports.set_status(tid, "deleted")
    except reports.TemplateError as exc:
        return _err(exc, 404)
    return {"ok": True}


@router.post("/templates/{tid}/duplicate")
def templates_duplicate(tid: str):
    """The same report on the other database. The SQL is written again for
    that database's tables (they differ), from the template's question."""
    tpl = reports.get(tid)
    if not tpl or tpl["status"] == "deleted":
        return _err(reports.TemplateError("No such template."), 404)
    other = data_sources.STAGING if tpl["source"] == data_sources.LIVE else data_sources.LIVE
    try:
        _src_or_400(other)
        p = reports.periods(other)["periods"]["latest_month"]
        question = tpl["question"] or f"{tpl['name']}. {tpl['description']}"
        out = _write_sql(question, other, p["from"], p["to"])
        if not out.get("template_sql") or out.get("problems"):
            raise reports.TemplateError(out.get("detail") or " ".join(out.get("problems") or [])
                                        or "No query could be written on the other database.")
        name = tpl["name"]
        if any(t["name"].lower() == name.lower() for t in reports.list_templates(other)):
            name = f"{name} ({other})"
        new = reports.create({"name": name, "description": tpl["description"],
                              "example_questions": tpl["example_questions"], "question": question,
                              "source": other, "sql": out["template_sql"],
                              "default_period": tpl["default_period"]})
    except reports.TemplateError as exc:
        return _err(exc)
    return {**new, "generated": {k: out[k] for k in ("sql", "replaced", "columns", "row_count")}}


class RunRequest(BaseModel):
    date_from: Optional[str] = None       # not needed by a template with no period
    date_to: Optional[str] = None
    estates: Optional[list[str]] = None
    version: Optional[int] = None


@router.post("/templates/{tid}/run")
def templates_run(tid: str, req: RunRequest):
    try:
        return reports.run_template(tid, req.date_from, req.date_to, req.estates, req.version)
    except reports.TemplateError as exc:
        return _err(exc, 404 if "No such" in str(exc) else 400)


@router.get("/templates/{tid}/export")
def templates_export(tid: str, date_from: Optional[str] = None, date_to: Optional[str] = None,
                     estates: Optional[str] = None,
                     format: Literal["csv", "xlsx"] = "xlsx"):
    try:
        codes = [e for e in (estates or "").split(",") if e.strip()] or None
        out = reports.run_template(tid, date_from, date_to, codes)
    except reports.TemplateError as exc:
        return _err(exc, 404 if "No such" in str(exc) else 400)
    if out["error"] and not out["rows"]:
        return _err(reports.TemplateError(out["error"]))
    body, mime, fname = reports.export_file(out, format)
    return Response(content=body, media_type=mime,
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})
