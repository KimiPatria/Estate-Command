"""
Starter report templates: the old report page's presets, as templates on both
databases (buildplan_access_reports.md A.4).

    python report_seed.py            # add the missing ones as drafts
    python report_seed.py --publish  # and publish each that passes the checks

Fixed against the old presets (checked 2026-11-18):
- the block inventory read SAP's ZEPMS table and summed BHA, which is text
  there (it failed on BA and K3); it reads m_block's current rows now (m_block
  keeps history: 255 rows for BA's 251 current blocks);
- "active" meant employee_status = 'A', a value neither live database has
  (BA: KHT/PKWT, K3: local/foreign/pending workers), so the counts were always
  0; employees are the current rows (valid_to >= today), grouped by status;
- the average bunch weight preset is dropped: t_abw is empty on BA and K3;
- the date-range presets counted back from today and came back empty;
  templates take their period from the latest data. Templates
already present (same name on the same database) are left alone.
"""

import argparse
import logging

import access
import reports

log = logging.getLogger("epms-report")

_LIVE_NOT_DELETED = "(o.oph_is_deleted = 0 OR o.oph_is_deleted IS NULL)"
_LIVE_PERIOD = "o.oph_created_date >= CAST(:date_from AS DATE) AND o.oph_created_date < CAST(:date_to_next AS DATE)"
_STG_OPH = ("o.WERKS IS NOT NULL AND (o.STATE IS NULL OR o.STATE <> 'D') "
            "AND o.BUDAT >= CAST(:date_from AS DATE) AND o.BUDAT < CAST(:date_to_next AS DATE)")

SEEDS = [
    # ── live (PostgreSQL, one database per estate; rows are tagged by estate) ─
    {
        "source": "live", "name": "Harvest by division",
        "description": "Harvest records and bunches by grading per division for the period, with the ripeness rate.",
        "example_questions": ["harvest per division last month", "ripeness rate by division",
                              "panen per divisi bulan lalu"],
        "sql": f"""SELECT o.oph_division_code AS division,
       COUNT(*) AS oph_records,
       SUM(o.bunches_total) AS total_bunches,
       SUM(o.bunches_ripe) AS ripe,
       SUM(o.bunches_unripe) AS unripe,
       SUM(o.bunches_underripe) AS underripe,
       SUM(o.bunches_overripe) AS overripe,
       SUM(o.bunches_rotten) AS rotten,
       ROUND(SUM(o.bunches_ripe) * 100.0 / NULLIF(SUM(o.bunches_total), 0), 1) AS ripeness_pct
FROM t_oph o
WHERE {_LIVE_NOT_DELETED}
  AND {_LIVE_PERIOD}
GROUP BY o.oph_division_code
ORDER BY o.oph_division_code""",
        "columns": [{"name": "oph_records", "label": "OPH records"}, {"name": "ripeness_pct", "label": "Ripeness %"}],
    },
    {
        "source": "live", "name": "Daily harvest by block",
        "description": "Bunches harvested per block per day for the period, by grading.",
        "example_questions": ["daily harvest per block", "panen harian per blok"],
        "sql": f"""SELECT o.oph_created_date AS date,
       o.oph_division_code AS division,
       o.oph_block_code AS block,
       COUNT(*) AS oph_records,
       SUM(o.bunches_total) AS total_bunches,
       SUM(o.bunches_ripe) AS ripe,
       SUM(o.bunches_unripe) AS unripe,
       SUM(o.bunches_overripe) AS overripe,
       SUM(o.bunches_rotten) AS rotten
FROM t_oph o
WHERE {_LIVE_NOT_DELETED}
  AND {_LIVE_PERIOD}
GROUP BY o.oph_created_date, o.oph_division_code, o.oph_block_code
ORDER BY o.oph_created_date, o.oph_division_code, o.oph_block_code""",
        "columns": [{"name": "oph_records", "label": "OPH records"}],
        "default_period": "latest_month",
    },
    {
        "source": "live", "name": "Attendance by employee",
        "description": "Days recorded and days closed per employee for the period.",
        "example_questions": ["attendance per employee", "absensi karyawan"],
        "sql": """SELECT e.employee_code AS code,
       e.employee_name AS name,
       e.employee_division_code AS division,
       e.employee_job_type AS job_type,
       COUNT(a.attendance_id) AS days_recorded,
       COUNT(a.attendance_id) FILTER (WHERE a.attendance_is_closed = 1) AS days_closed
FROM t_attendance a
JOIN m_employee e ON e.employee_code = a.attendance_employee_code AND e.employee_valid_to >= CURRENT_DATE
WHERE a.attendance_date >= CAST(:date_from AS DATE) AND a.attendance_date < CAST(:date_to_next AS DATE)
GROUP BY e.employee_code, e.employee_name, e.employee_division_code, e.employee_job_type
ORDER BY e.employee_division_code, e.employee_name""",
    },
    {
        "source": "live", "name": "Block inventory by maturity",
        "description": "Number of blocks and hectares per maturity state (no period: the block list as it is now).",
        "example_questions": ["how many blocks per maturity state", "luas blok per status"],
        "sql": """SELECT b.block_state AS maturity,
       COUNT(*) AS blocks,
       ROUND(COALESCE(SUM(b.block_hectarage), 0)::numeric, 2) AS hectares
FROM m_block b
WHERE b.block_valid_to >= CURRENT_DATE
GROUP BY b.block_state
ORDER BY b.block_state""",
    },
    {
        "source": "live", "name": "Employee directory",
        "description": "Every current employee with division, job and status (no period).",
        "example_questions": ["list of employees", "daftar karyawan"],
        "sql": """SELECT e.employee_code AS code,
       e.employee_name AS name,
       e.employee_division_code AS division,
       e.employee_job_code AS job_code,
       e.employee_job_type AS job_type,
       e.employee_status AS status
FROM m_employee e
WHERE e.employee_valid_to >= CURRENT_DATE
ORDER BY e.employee_division_code, e.employee_name""",
    },
    {
        "source": "live", "name": "Workforce summary",
        "description": "Current employees per employment status and job type (no period).",
        "example_questions": ["how many employees", "jumlah karyawan per kebun"],
        "sql": """SELECT e.employee_status AS status,
       e.employee_job_type AS job_type,
       COUNT(*) AS employees
FROM m_employee e
WHERE e.employee_valid_to >= CURRENT_DATE
GROUP BY e.employee_status, e.employee_job_type
ORDER BY e.employee_status, e.employee_job_type""",
    },

    # ── staging (SQL Server, every estate in one database) ─────────────────
    {
        "source": "staging", "name": "Harvest by division",
        "description": "Harvest tickets, ripe bunches and loose fruit per estate and division for the period.",
        "example_questions": ["harvest per division last month", "panen per divisi bulan lalu",
                              "ripe bunches by division"],
        "sql": f"""SELECT e.NAME1 AS estate,
       d.NAME1 AS division,
       COUNT(*) AS tickets,
       SUM(o.ZMASAK) AS ripe_bunches,
       SUM(TRY_CAST(o.ZBRONDOLAN AS decimal(18, 2))) AS loose_fruit
FROM OPH o
JOIN BLK b ON b.ESTNR = RIGHT(o.WERKS, 2) AND b.BLOCK = o.BLOCK AND b.KDATE = '9999-12-31'
JOIN DIV d ON d.ESTNR = b.ESTNR AND d.DIVNR = b.DIVNR AND d.KDATE = '9999-12-31'
JOIN EST e ON e.WERKS = o.WERKS AND e.KDATE = '9999-12-31'
WHERE {_STG_OPH}
GROUP BY e.NAME1, d.NAME1
ORDER BY e.NAME1, d.NAME1""",
    },
    {
        "source": "staging", "name": "Daily harvest by block",
        "description": "Harvest tickets and ripe bunches per block per day for the period.",
        "example_questions": ["daily harvest per block", "panen harian per blok"],
        "sql": f"""SELECT o.BUDAT AS date,
       e.NAME1 AS estate,
       b.DIVNR AS division,
       o.BLOCK AS block,
       COUNT(*) AS tickets,
       SUM(o.ZMASAK) AS ripe_bunches
FROM OPH o
JOIN BLK b ON b.ESTNR = RIGHT(o.WERKS, 2) AND b.BLOCK = o.BLOCK AND b.KDATE = '9999-12-31'
JOIN EST e ON e.WERKS = o.WERKS AND e.KDATE = '9999-12-31'
WHERE {_STG_OPH}
GROUP BY o.BUDAT, e.NAME1, b.DIVNR, o.BLOCK
ORDER BY o.BUDAT, e.NAME1, b.DIVNR, o.BLOCK""",
    },
    {
        "source": "staging", "name": "Tonnes delivered per day",
        "description": "Tonnes delivered to the mill per estate per day for the period, each trip's weight counted once.",
        "example_questions": ["tonnes delivered per day", "tonase harian ke pabrik"],
        "sql": """SELECT e.NAME1 AS estate,
       t.d AS date,
       COUNT(*) AS trips,
       SUM(t.w) / 1000.0 AS tonnes
FROM (SELECT ESTNR, SPB, MIN(BUDAT) AS d, MAX(WB_QTY_TOTAL) AS w
      FROM FDN
      WHERE BUDAT >= CAST(:date_from AS DATE) AND BUDAT < CAST(:date_to_next AS DATE)
      GROUP BY ESTNR, SPB) t
JOIN EST e ON e.ESTNR = t.ESTNR AND e.KDATE = '9999-12-31'
WHERE t.w > 0
GROUP BY e.NAME1, t.d
ORDER BY t.d, e.NAME1""",
    },
    {
        "source": "staging", "name": "Attendance by employee",
        "description": "Days present, absent (mangkir) and recorded per employee for the period.",
        "example_questions": ["attendance per employee", "absensi karyawan", "who was absent most"],
        "sql": """SELECT a.PRFNR AS estate,
       a.EMPNR AS employee,
       MAX(m.ENAME) AS name,
       MAX(m.JBCDE) AS job,
       SUM(CASE WHEN a.ATDCD IN ('K', 'KS', 'KT') THEN 1 ELSE 0 END) AS days_present,
       SUM(CASE WHEN a.ATDCD = 'M' THEN 1 ELSE 0 END) AS days_absent,
       COUNT(*) AS days_recorded
FROM ATD a
LEFT JOIN EMP m ON m.EMPNR = a.EMPNR AND a.BUDAT BETWEEN m.KDATB AND m.KDATE
WHERE a.BUDAT >= CAST(:date_from AS DATE) AND a.BUDAT < CAST(:date_to_next AS DATE)
GROUP BY a.PRFNR, a.EMPNR
ORDER BY a.PRFNR, MAX(m.ENAME)""",
        "columns": [{"name": "days_absent", "label": "Days absent (mangkir)"}],
    },
    {
        "source": "staging", "name": "Block inventory by maturity",
        "description": "Blocks, hectares and palms per estate and maturity state (no period: the current block list).",
        "example_questions": ["how many blocks per maturity state", "luas blok per status"],
        "sql": """SELECT e.NAME1 AS estate,
       b.BSTATE AS maturity,
       COUNT(*) AS blocks,
       SUM(b.BHA) AS hectares,
       SUM(b.POINT) AS palms
FROM BLK b
JOIN EST e ON e.ESTNR = b.ESTNR AND e.KDATE = '9999-12-31'
WHERE b.KDATE = '9999-12-31'
GROUP BY e.NAME1, b.BSTATE
ORDER BY e.NAME1, b.BSTATE""",
    },
    {
        "source": "staging", "name": "Employee directory",
        "description": "Every current employee with estate, division, job and status (no period).",
        "example_questions": ["list of employees", "daftar karyawan"],
        "sql": """SELECT m.PRFNR AS estate,
       m.DIVNR AS division,
       m.EMPNR AS employee,
       m.ENAME AS name,
       m.JBCDE AS job,
       m.SEX AS sex,
       m.STATS AS status
FROM EMP m
WHERE m.KDATE = '9999-12-31'
ORDER BY m.PRFNR, m.DIVNR, m.ENAME""",
    },
]


def seed(publish: bool = False, sources: tuple = ("live", "staging")) -> list[dict]:
    """Add the missing seed templates; returns [{"name", "source", "result"}]."""
    import data_sources
    out = []
    for s in SEEDS:
        if s["source"] not in sources:
            continue
        if not data_sources.get(s["source"]).available:
            out.append({"name": s["name"], "source": s["source"], "result": "database not configured"})
            continue
        have = [t for t in reports.list_templates(s["source"]) if t["name"].lower() == s["name"].lower()]
        if have:
            out.append({"name": s["name"], "source": s["source"], "result": f"already there ({have[0]['status']})"})
            continue
        fields = {"default_period": "latest_month", "question": s["description"], **s}
        tpl = reports.create(fields, origin="seed")
        result = "draft"
        if publish:
            try:
                reports.publish(tpl["id"])
                result = "published"
            except reports.TemplateError as exc:
                result = f"draft ({exc})"
        out.append({"name": s["name"], "source": s["source"], "result": result})
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--publish", action="store_true", help="publish each seed that passes the checks")
    args = ap.parse_args()
    with access.acting_as(None):
        for row in seed(publish=args.publish):
            print(f"{row['source']:<8} {row['name']:<32} {row['result']}")
