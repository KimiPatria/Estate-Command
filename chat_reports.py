"""
Saved report templates in the chat (buildplan_access_reports.md Part C).

The report admins' published templates are offered in the chat, and running
one needs no model call: the SQL is fixed, only the period and the estates are
filled in (reports.run_template, which also applies the account's estates).
This is conversation-layer behaviour, outside the model pipeline, like the
ask-back and the follow-up buttons.

What happens to a message, in order (chat_router calls route() before the
intent router):

  - the page's Run button (a structured action) runs a template;
  - after a report result, "same for EC", "change to March", "last 3 months"
    run it again with the new estate or period, and "chart that" charts it;
  - after an offer ("run the saved report, or write a new query?") the two
    buttons are answered;
  - "what reports are there?" lists the templates;
  - a message that asks for a report ("laporan panen per divisi"), or matches
    one template very closely, gets that template's card: period chips,
    estates, Run. Several close ones get a short pick list.

After the intent router says "data", offer() asks back when one template is a
good match but not a near-copy: run the saved report, or write a new query.

Matching is local, no model call: every published template's name,
description and example questions are embedded with the retrieval model
(retrieval._embed, in memory, rebuilt when the template list changes; no
Chroma, so two servers can't collide) and scored per text as
0.55 x cosine + 0.45 x word overlap. The overlap carries the Indonesian
example questions, which the English embedding model reads poorly. Unrelated
questions score about 0.4; an example question asked as written scores 1.0.
"""

from __future__ import annotations

import logging
import math
import re
import threading
from datetime import date, timedelta
from typing import Optional

import data_sources
import reports

log = logging.getLogger("epms-chat")

ROUTE = "report"            # a template card, a pick list, or a result
OFFER = "report_offer"      # ask-back: the saved report, or a new query

STRONG = 0.85               # a card without being asked for a report
NEAR = 0.75                 # ask back on a data question (0.70 offered Workforce summary for "men and women")
ASKED = 0.55                # the message asks for a report: show what fits
MARGIN = 0.08               # best ahead of the next by this much -> one card, else a pick list
MAX_PICK = 4

_REPORT_WORD = re.compile(r"\b(?:reports?|laporan|template|templates|rekap|rekapan|rekapitulasi)\b", re.IGNORECASE)
# "What reports are there?", not "show me the attendance report" (one report, by name).
_LIST = re.compile(
    r"\b(?:what|which|any|list(?:\s+of)?|show(?:\s+me)?|all)\b(?:\s+\w+){0,3}?\s+(?:saved\s+)?(?:reports|templates)\b"
    r"|\b(?:reports|templates)\b.{0,12}\b(?:are\s+there|available|do\s+(?:we|you|i)\s+have)\b"
    r"|\b(?:daftar|semua|ada)\s+(?:laporan|template|rekap)\b|\blaporan\s+apa(?:\s+saja)?\b",
    re.IGNORECASE)

_STOP = set(
    "the a an of in on for to by per and or with from at is are was were be what which how show me give list all my "
    "our us please can could would you i we last this next month months week weeks year years day days daily monthly "
    "report reports laporan template templates rekap rekapan tolong berikan tampilkan lihat yang di dan untuk dari "
    "ke ini itu bulan minggu tahun hari lalu terakhir saya kami ada apa saja".split())


def indonesian(message: str) -> bool:
    """Is the reply in Indonesian? The decision made for this message (chat_language)."""
    import chat_language
    return chat_language.is_id(message)


def wants_report(message: str) -> bool:
    return bool(_REPORT_WORD.search(message or ""))


def asks_list(message: str) -> bool:
    return bool(_LIST.search(message or ""))


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in _STOP and len(w) > 1}


def _cos(a, b) -> float:
    na = math.sqrt(sum(x * x for x in a)) or 1e-9
    nb = math.sqrt(sum(y * y for y in b)) or 1e-9
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


# ── the index ──────────────────────────────────────────────────────────────

_index: dict[str, tuple[tuple, list]] = {}      # source -> (signature, [(template, text, words, vector)])
_index_lock = threading.Lock()


def _embed(texts: list[str]) -> list[list[float]]:
    import retrieval
    return retrieval._embed(texts)


def published(source: str) -> list[dict]:
    return reports.list_templates(source, "published")


def _entries(source: str) -> list:
    tpls = published(source)
    sig = tuple((t["id"], t["version"]) for t in tpls)
    with _index_lock:
        hit = _index.get(source)
        if hit and hit[0] == sig:
            return hit[1]
    texts, owners = [], []
    for t in tpls:
        for x in [t["name"], t["description"], *(t.get("example_questions") or [])]:
            if x and x.strip():
                texts.append(x.strip())
                owners.append(t)
    vecs = _embed(texts) if texts else []
    entries = [(t, x, _words(x), v) for t, x, v in zip(owners, texts, vecs)]
    with _index_lock:
        _index[source] = (sig, entries)
    return entries


def match(message: str, source: str) -> list[dict]:
    """[{"template", "score"}] best first, one per template."""
    entries = _entries(source)
    if not entries or not (message or "").strip():
        return []
    qv = _embed([message])[0]
    qw = _words(message)
    best: dict[str, dict] = {}
    for t, _, words, vec in entries:
        lex = len(qw & words) / len(qw | words) if qw and words else 0.0
        score = 0.55 * _cos(qv, vec) + 0.45 * lex
        cur = best.get(t["id"])
        if cur is None or score > cur["score"]:
            best[t["id"]] = {"template": t, "score": round(score, 3)}
    return sorted(best.values(), key=lambda m: -m["score"])


# ── what the page draws ────────────────────────────────────────────────────

def card(t: dict) -> dict:
    return {k: t.get(k) for k in ("id", "version", "name", "description", "has_period", "default_period", "source")}


def payload(mode: str, templates: list[dict], source: str, **extra) -> dict:
    """The `report` field of a chat answer: what the page draws under it.
    mode: card (one template), pick (a few), list (every one), result."""
    out = {"mode": mode, "source": source, "templates": [card(t) for t in templates]}
    if mode != "result":
        try:
            out["periods"] = reports.periods(source)
        except Exception as exc:
            log.warning("[chat] report periods unavailable: %s", exc)
            out["periods"] = None
        out["estates"] = reports.estate_choices(source)
    out.update(extra)
    return out


# ── periods written in a message ───────────────────────────────────────────

_MONTHS = {
    "january": 1, "jan": 1, "januari": 1, "february": 2, "feb": 2, "februari": 2, "march": 3, "mar": 3, "maret": 3,
    "april": 4, "apr": 4, "may": 5, "mei": 5, "june": 6, "jun": 6, "juni": 6, "july": 7, "jul": 7, "juli": 7,
    "august": 8, "aug": 8, "agustus": 8, "agu": 8, "september": 9, "sep": 9, "sept": 9, "october": 10, "oct": 10,
    "oktober": 10, "okt": 10, "november": 11, "nov": 11, "december": 12, "dec": 12, "desember": 12, "des": 12,
}
_MONTH_RE = re.compile(r"\b(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\b(?:\s+(20\d{2}))?", re.IGNORECASE)
_N_MONTHS = re.compile(r"\b(?:last|past|previous)?\s*(\d{1,2})\s*(?:full\s+)?(?:months?|bulan)(?:\s+terakhir)?\b", re.IGNORECASE)
_YTD = re.compile(r"\b(?:ytd|year\s+to\s+date|this\s+year|tahun\s+ini)\b", re.IGNORECASE)
_LAST_MONTH = re.compile(r"\b(?:last|previous|latest)\s+(?:full\s+)?month\b|\bbulan\s+(?:lalu|kemarin|terakhir)\b", re.IGNORECASE)
_YEAR_ONLY = re.compile(r"\b(?:in\s+|tahun\s+|year\s+)?(20\d{2})\b", re.IGNORECASE)
_ISO = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")


def _month_end(y: int, m: int) -> date:
    return (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1))


def parse_period(text: str, source: str) -> Optional[dict]:
    """{"from", "to", "label"} for a period written in the message, resolved
    against the latest data (never today); None when none is written."""
    t = text or ""
    p = reports.periods(source)
    latest = date.fromisoformat(p["latest_data"])
    isos = _ISO.findall(t)
    if len(isos) >= 2:
        a, b = sorted(isos[:2])
        return {"from": a, "to": b, "label": f"{a} to {b}"}
    if _YTD.search(t):
        return dict(p["periods"]["ytd"])
    m = _N_MONTHS.search(t)
    if m and 1 <= int(m.group(1)) <= 36 and not _MONTH_RE.search(t.replace(m.group(0), "")):
        n = int(m.group(1))
        end = date.fromisoformat(p["periods"]["latest_month"]["to"])
        start = end.replace(day=1)
        for _ in range(n - 1):
            start = (start - timedelta(days=1)).replace(day=1)
        return {"from": start.isoformat(), "to": end.isoformat(), "label": f"Last {n} full months"}
    if _LAST_MONTH.search(t):
        return dict(p["periods"]["latest_month"])
    for name, year in _MONTH_RE.findall(t):
        if name.lower() == "may" and not year and not re.search(r"\b(?:in|for|to|bulan)\s+may\b", t, re.IGNORECASE):
            continue                                  # "may I", "it may"
        mo = _MONTHS[name.lower()]
        y = int(year) if year else (latest.year if mo <= latest.month else latest.year - 1)
        start, end = date(y, mo, 1), _month_end(y, mo)
        return {"from": start.isoformat(), "to": end.isoformat(), "label": start.strftime("%B %Y")}
    m = _YEAR_ONLY.search(t)
    if m:
        y = int(m.group(1))
        end = min(date(y, 12, 31), latest) if y == latest.year else date(y, 12, 31)
        return {"from": date(y, 1, 1).isoformat(), "to": end.isoformat(), "label": str(y)}
    return None


def estates_named(text: str, source: str) -> list[str]:
    """Estate codes (as reports.estate_choices names them) written in the message."""
    src = data_sources.get(source)
    if src.entities:
        return src.detect_entities(text)
    from estates import detect_estate_mentions
    return [src.scopes[e]["label"] for e in detect_estate_mentions(text) if e in src.scopes]


# ── follow-ups on a report turn ────────────────────────────────────────────

_EVERY_ESTATE = re.compile(r"\b(?:all|every|semua)\s+(?:the\s+)?(?:estates?|kebun)\b", re.IGNORECASE)
_SAME = re.compile(r"\b(?:same|again|instead|change|switch|only|just|for|now|sama|ganti|ubah|hanya|untuk|lagi)\b",
                   re.IGNORECASE)


def rerun(message: str, last: dict, source: str) -> Optional[dict]:
    """New parameters for the last report result when the message only changes
    its period or estates ("same for EC", "change to March", "last 3 months");
    None when it is about something else."""
    meta = (last.get("meta") or {}).get("template")
    if not meta or last.get("route") != ROUTE or meta.get("source") != source:
        return None
    words = len((message or "").split())
    if words > 10 or wants_report(message) and not _SAME.search(message):
        return None
    from error_handler import _DOMAIN_TERMS
    period = parse_period(message, source) if meta.get("has_period") else None
    named = estates_named(message, source)
    every = bool(_EVERY_ESTATE.search(message))
    if not (period or named or every):
        return None
    # "harvest in EC for March" names data: that is a new question, unless it
    # points back. Estate words ("all estates", "kebun C") are not data words here.
    plain = re.sub(r"\b(?:estates?|kebun|plasma|divisions?)\b", " ", _EVERY_ESTATE.sub(" ", message), flags=re.IGNORECASE)
    if _DOMAIN_TERMS.search(plain) and not _SAME.search(message):
        return None
    out = {"template_id": meta["id"], "date_from": meta.get("date_from"), "date_to": meta.get("date_to"),
           "estates": meta.get("estates")}
    if period:
        out["date_from"], out["date_to"] = period["from"], period["to"]
    if every:
        out["estates"] = None
    elif named:
        out["estates"] = named
    return out


# ── deciding ───────────────────────────────────────────────────────────────

def option_run(t: dict, lang_id: bool) -> str:
    return f"Jalankan laporan tersimpan “{t['name']}”" if lang_id else f"Run the saved report “{t['name']}”"


def option_new(lang_id: bool) -> str:
    return "Tulis query baru" if lang_id else "Write a new query"


def route(message: str, history: list[dict], source: str) -> Optional[dict]:
    """What to do with a message before the intent router, or None for "not a
    report matter". Returns {"kind": ...}:

      run       {"params"}                    run a template (follow-up on a result)
      chart     {"turn"}                      chart the last result, no query
      card      {"templates", "mode"}         show a card / pick list / the list
      question  {"question"}                  the offer's "new query": answer this instead
    """
    import chat_forecast
    from chat_charts import wants_chart

    last = history[-1] if history else None
    if last and last.get("route") in (OFFER, ROUTE):
        meta = last.get("meta") or {}
        lang_id = bool(meta.get("indonesian"))
        if last["route"] == OFFER:
            tpl = reports.get(meta.get("template_id") or "")
            if tpl and tpl["status"] == "published" and message.strip() == option_run(tpl, lang_id):
                return {"kind": "card", "mode": "card", "templates": [tpl]}
        # The offer's other button, or the one under a card nobody asked for.
        if message.strip() in (option_new(lang_id), option_new(not lang_id)) and meta.get("question"):
            return {"kind": "question", "question": meta["question"]}
    if last and last.get("route") == ROUTE and (last.get("meta") or {}).get("template"):
        if wants_chart(message) and len(message.split()) <= 6 and last.get("rows"):
            return {"kind": "chart", "turn": last}
        params = rerun(message, last, source)
        if params:
            return {"kind": "run", "params": params}
    if chat_forecast.wants_forecast(message):
        return None
    if asks_list(message):
        tpls = published(source)
        return {"kind": "card", "mode": "list", "templates": tpls}
    asked = wants_report(message)
    found = match(message, source) if (asked or len(message.split()) >= 2) else []
    if not found:
        return None
    best = found[0]
    if asked and best["score"] >= ASKED:
        close = [m for m in found if m["score"] >= best["score"] - MARGIN and m["score"] >= ASKED][:MAX_PICK]
        if len(close) == 1:
            return {"kind": "card", "mode": "card", "templates": [best["template"]]}
        return {"kind": "card", "mode": "pick", "templates": [m["template"] for m in close]}
    # "A report of fertiliser usage" with no template for it: answered as a
    # normal question (the pipeline writes the query).
    if best["score"] >= STRONG and (len(found) == 1 or found[1]["score"] < best["score"] - MARGIN):
        return {"kind": "card", "mode": "card", "templates": [best["template"]], "strong": True}
    return None


def offer(message: str, source: str) -> Optional[dict]:
    """A data question one template answers well: the template to offer, or None."""
    found = match(message, source)
    if not found:
        return None
    best = found[0]
    if best["score"] < NEAR or (len(found) > 1 and found[1]["score"] >= best["score"] - 0.03):
        return None
    return best["template"]


# ── running ────────────────────────────────────────────────────────────────

def label_period(date_from: Optional[str], date_to: Optional[str]) -> str:
    if not date_from:
        return ""
    a, b = date.fromisoformat(date_from), date.fromisoformat(date_to)
    if a.day == 1 and b == _month_end(b.year, b.month) and (a.year, a.month) == (b.year, b.month):
        return a.strftime("%B %Y")
    fmt = lambda d: f"{d.day} {d.strftime('%b')} {d.year}"
    return f"{fmt(a)} – {fmt(b)}"


def run(params: dict, source: str) -> dict:
    """Run a published template of this database for the account. Raises
    reports.TemplateError with a plain message when it can't."""
    tpl = reports.get(params.get("template_id") or "")
    if not tpl or tpl["status"] != "published":
        raise reports.TemplateError("That saved report isn't available any more.")
    if tpl["source"] != source:
        raise reports.TemplateError(f"“{tpl['name']}” is a report on the other database; switch the database first.")
    d_from, d_to = params.get("date_from"), params.get("date_to")
    if tpl["has_period"] and not (d_from and d_to):
        p = reports.periods(source)["periods"][tpl.get("default_period") or "latest_month"]
        d_from, d_to = p["from"], p["to"]
    if not tpl["has_period"]:
        d_from = d_to = None
    estates = params.get("estates") or None
    out = reports.run_template(tpl["id"], d_from, d_to, estates)
    out["template"] = tpl
    out["date_from"], out["date_to"] = d_from, d_to
    out["estates_asked"] = estates
    return out


def export_link(tpl: dict, d_from: Optional[str], d_to: Optional[str], estates: Optional[list[str]],
                fmt: str = "xlsx") -> str:
    from urllib.parse import urlencode
    q = {"template_id": tpl["id"], "format": fmt}
    if d_from:
        q.update(date_from=d_from, date_to=d_to)
    if estates:
        q["estates"] = ",".join(estates)
    return "/chat/report-export?" + urlencode(q)


def result_answer(out: dict, lang_id: bool, shown: int) -> str:
    tpl = out["template"]
    bits = [f"**{tpl['name']}**"]
    per = label_period(out["date_from"], out["date_to"])
    if per:
        bits.append(per)
    bits.append(", ".join(out["estates_used"]) or ("tidak ada kebun" if lang_id else "no estate"))
    n = out["row_count"]
    bits.append((f"{n:,} baris" if lang_id else f"{n:,} row{'s' if n != 1 else ''}")
                + (" (dipotong di batas baris)" if lang_id and out["truncated"] else
                   " (cut at the row limit)" if out["truncated"] else ""))
    line = " · ".join(bits)
    extra = []
    if out.get("error"):
        extra.append(("Sebagian gagal: " if lang_id else "Part of it failed: ") + out["error"])
    if n == 0 and not out.get("error"):
        extra.append("Tidak ada data untuk periode ini." if lang_id else "There is no data for this period.")
    if n > shown:
        extra.append((f"Tabel di bawah menampilkan {shown:,} baris pertama." if lang_id
                      else f"The table below shows the first {shown:,} rows."))
    link_x = export_link(tpl, out["date_from"], out["date_to"], out["estates_asked"], "xlsx")
    link_c = export_link(tpl, out["date_from"], out["date_to"], out["estates_asked"], "csv")
    if n:
        extra.append(f"[{'Unduh Excel' if lang_id else 'Download Excel'}]({link_x}) · [CSV]({link_c})")
    return "\n\n".join([line, *extra])


def result_suggestions(tpl: dict, out: dict, lang_id: bool) -> list[str]:
    if not tpl.get("has_period"):
        return []
    now = (out["date_from"], out["date_to"])
    p = reports.periods(tpl["source"])["periods"]
    labels = {"latest_month": ("Same report for the latest full month", "Laporan yang sama untuk bulan lalu"),
              "last_3_months": ("Same report for the last 3 months", "Laporan yang sama untuk 3 bulan terakhir"),
              "ytd": ("Same report, year to date", "Laporan yang sama untuk tahun ini")}
    return [labels[k][1 if lang_id else 0] for k in ("latest_month", "last_3_months", "ytd")
            if (p[k]["from"], p[k]["to"]) != now][:2]


def card_answer(mode: str, templates: list[dict], lang_id: bool, db_label: str) -> str:
    if mode == "card" and templates:
        t = templates[0]
        if lang_id:
            return (f"Ada laporan tersimpan untuk ini: **{t['name']}**."
                    + (" Pilih periodenya, lalu jalankan." if t.get("has_period") else " Jalankan untuk melihatnya."))
        return (f"There's a saved report for this: **{t['name']}**."
                + (" Pick the period and run it." if t.get("has_period") else " Run it to see it."))
    if mode == "pick":
        return ("Beberapa laporan tersimpan cocok. Pilih satu:" if lang_id
                else "A few saved reports fit. Pick one:")
    if not templates:
        return (f"Belum ada laporan tersimpan di {db_label}. Tanyakan saja datanya, saya akan menulis query-nya."
                if lang_id else f"There are no saved reports on {db_label} yet. Ask for the data and I'll write a query.")
    return (f"Laporan tersimpan di {db_label}:" if lang_id else f"These are the saved reports on {db_label}:")
