"""
One-off: the old report page's saved templates (query_history.db,
saved_templates) into the new template store as drafts
(buildplan_access_reports.md A.4).

    python migrate_old_templates.py            # list what would happen
    python migrate_old_templates.py --apply    # do it

Each old row is converted, not rewritten by the model: its {{DATE_FROM}} /
{{DATE_TO}} (or :start_date / :end_date) placeholders become the bound
parameters. "temp" rows are skipped. Nothing is published: a report admin
reviews each draft on the Templates tab and publishes it there. The old table
is left as it is.
"""

import argparse
import re
import sqlite3
from pathlib import Path

import access
import reports

OLD_DB = Path(__file__).parent / "query_history.db"
_SKIP = re.compile(r"^\s*temp(\s*\d+)?\s*$", re.IGNORECASE)


def convert(sql: str) -> str:
    s = sql.strip().rstrip(";")
    for pat, param in [(r"'?\{\{\s*(?:DATE_FROM|start_date)\s*\}\}'?", "date_from"),
                       (r"'?\{\{\s*(?:DATE_TO|end_date)\s*\}\}'?", "date_to"),
                       (r"(?<![:\w]):start_date\b", "date_from"),
                       (r"(?<![:\w]):end_date\b", "date_to")]:
        s = re.sub(pat, f"CAST(:{param} AS DATE)", s, flags=re.IGNORECASE)
    s = re.sub(r"'?\{\{\s*GRANULARITY\s*\}\}'?", "'month'", s, flags=re.IGNORECASE)
    return s


def plan() -> list[dict]:
    if not OLD_DB.exists():
        return []
    conn = sqlite3.connect(OLD_DB)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT * FROM saved_templates ORDER BY created_at").fetchall()
    except sqlite3.OperationalError:
        return []
    out = []
    taken = {t["name"].lower() for t in reports.list_templates("live")}
    for r in rows:
        name = (r["name"] or "").strip()
        item = {"old_id": r["id"], "name": name, "action": "", "sql": None, "problems": []}
        if _SKIP.match(name):
            item["action"] = "skip (scratch template)"
            out.append(item)
            continue
        sql = convert(r["template_sql"] or r["original_sql"])
        problems = reports.check_sql(sql, "live")
        # The chat's data rules (approval vs harvest date, deleted rows, area
        # fan-out) were written after most of these were saved.
        import data_sources
        live = data_sources.get(data_sources.LIVE)
        finding = live.lint(sql, r["original_prompt"] or name) if live.lint else None
        if finding:
            problems.append("Data rule: " + finding.split("\n")[0][:300])
        if not reports.has_period(sql) and re.search(r"'\d{4}-\d{2}(-\d{2})?'", sql):
            problems.append("It has fixed dates in the SQL: replace them with :date_from / :date_to before publishing.")
        short = name if len(name) <= 60 else name[:57].rstrip() + "..."
        n, final = 2, short
        while final.lower() in taken:
            final, n = f"{short} ({n})", n + 1
        taken.add(final.lower())
        item.update(name=final, action="draft", sql=sql, problems=problems, question=r["original_prompt"] or name)
        out.append(item)
    return out


def apply(items: list[dict]) -> int:
    done = 0
    for it in items:
        if it["action"] != "draft":
            continue
        reports.create({
            "name": it["name"], "source": "live", "sql": it["sql"], "question": it["question"],
            "description": ("Migrated from the old report page. Check it, describe it, then publish. "
                            + " ".join(it["problems"])).strip(),
        }, origin="migrated")
        done += 1
    return done


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    with access.acting_as(None):
        items = plan()
        for it in items:
            print(f"- {it['name'][:60]:<62} {it['action']}" + (f"  [{'; '.join(it['problems'])}]" if it["problems"] else ""))
        if args.apply:
            print(f"{apply(items)} drafts created.")
        else:
            print("Dry run: nothing written. Add --apply to create the drafts.")
