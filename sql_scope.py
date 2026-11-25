"""
Estate scope for queries (buildplan_access_reports.md B.4).

The live databases are one engine per estate, so a scope is a choice of
engines (live_scope_ids). The staging database holds every estate in one set
of tables, so a scope has to be inside the SQL. Asking the model to write the
WHERE and checking it would trust the model; instead restrict_staging()
rewrites the query so every estate-keyed table is read through a filtered
derived table:

    FROM OPH o JOIN BLK b ...
 -> FROM (SELECT * FROM dbo.OPH WHERE WERKS IN ('00EC')) AS o
    JOIN (SELECT * FROM dbo.BLK WHERE ESTNR IN ('EC')) AS b ...

Whatever the query does with those tables, it only sees the allowed estates.
A table this module does not know is refused (ScopeError), as is SQL sqlglot
cannot parse: for a restricted user, a query that cannot be scoped is not run.

The same rewrite narrows a report template on staging to the estates picked.
"""

from __future__ import annotations

from typing import Iterable, Optional

import sqlglot
from sqlglot import exp

import access

# Staging table -> the column that names its estate, and which form of the
# estate code that column holds (data_sources._STAGING_ENTITIES).
# OVT and GWO carry both WERKS and PRFNR; 469 OVT rows have no WERKS but every
# row has PRFNR (checked 2026-11-18), so they are keyed on PRFNR. OPH's 6 rows
# without WERKS are excluded by business rule 1 anyway.
STAGING_KEYS: dict[str, tuple[str, str]] = {
    "OPH": ("WERKS", "werks"),
    "FDN": ("ESTNR", "code"), "BLK": ("ESTNR", "code"), "DIV": ("ESTNR", "code"), "EST": ("ESTNR", "code"),
    "ATD": ("PRFNR", "prfnr"), "EMP": ("PRFNR", "prfnr"), "MEM": ("PRFNR", "prfnr"),
    "GWO": ("PRFNR", "prfnr"), "OVT": ("PRFNR", "prfnr"),
}
# Lookups with no estate in them.
STAGING_FREE = {"ATC", "ACT"}


class ScopeError(ValueError):
    """The query cannot be limited to the allowed estates; it must not run."""


def _values(kind: str, codes: list[str], entities: dict) -> list[str]:
    out = []
    for c in codes:
        ent = entities[c]
        out.append(c if kind == "code" else ent[kind])
    return out


def restrict_staging(sql: str, codes: Iterable[str], entities: dict) -> str:
    """`sql` (T-SQL) rewritten so each estate-keyed table only holds `codes`."""
    codes = [c for c in codes if c in entities]
    if not codes:
        raise ScopeError("No estate in scope.")
    try:
        tree = sqlglot.parse_one(sql, read="tsql")
    except Exception as exc:
        raise ScopeError(f"The query could not be read to apply the estate scope ({str(exc)[:120]}).")
    if tree is None:
        raise ScopeError("Empty query.")
    cte_names = {c.alias_or_name.upper() for c in tree.find_all(exp.CTE)}
    tables = list(tree.find_all(exp.Table))
    for table in tables:
        name = (table.name or "").upper()
        if not name:
            raise ScopeError("A table in the query could not be identified.")
        qualified = bool(table.args.get("db") or table.args.get("catalog"))
        if name in cte_names and not qualified:
            continue
        db = (table.db or "").lower()
        if table.catalog or db not in ("", "dbo"):
            raise ScopeError(f"Table {table.sql(dialect='tsql')} is outside the scoped tables.")
        if name in STAGING_FREE:
            continue
        if name not in STAGING_KEYS:
            raise ScopeError(f"Table {name} cannot be limited to an estate, so it is not available "
                             f"to accounts limited to some estates.")
        col, kind = STAGING_KEYS[name]
        alias = table.alias or table.name
        inner = (exp.select("*")
                 .from_(exp.Table(this=exp.to_identifier(table.name), db=exp.to_identifier("dbo")))
                 .where(exp.column(col).isin(*[exp.Literal.string(v) for v in _values(kind, codes, entities)])))
        table.replace(exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier(alias))))
    return tree.sql(dialect="tsql")


# ── what the current user may see, per source ──────────────────────────────

def live_scope_ids(scopes: dict, order: list[str], user: Optional[access.User] = None) -> list[str]:
    """Live engine ids (ba, k3) the user may query, in display order."""
    user = user or access.current()
    if user is None:
        return list(order)
    return [e for e in order if user.allows(scopes[e]["label"])]


def staging_codes(entities: dict, user: Optional[access.User] = None) -> list[str]:
    """Staging estate codes (EA, EB, ...) the user may query, in registry order."""
    user = user or access.current()
    if user is None:
        return list(entities)
    return [c for c in entities if user.allows(c)]


def restricted_on(src, user: Optional[access.User] = None) -> bool:
    """True when the user can't see every estate of this data source."""
    user = user or access.current()
    if user is None or user.every_estate:
        return False
    if src.entities:
        return len(staging_codes(src.entities, user)) < len(src.entities)
    return len(live_scope_ids(src.scopes, src.scope_order, user)) < len(src.scope_order)


def allowed_labels(src, user: Optional[access.User] = None) -> list[str]:
    """Display names of the estates the user may query on this source."""
    if src.entities:
        return [src.entities[c]["label"] for c in staging_codes(src.entities, user)]
    return [src.scopes[e]["label"] for e in live_scope_ids(src.scopes, src.scope_order, user)]


def scope_sql(sql: str, src, codes: Optional[list[str]] = None) -> str:
    """The SQL to run on `src` for the current user. On staging, narrowed to
    `codes` (or the user's estates) when that is less than every estate; on
    live the SQL is unchanged (the scope is the choice of engines)."""
    if not src.entities:
        return sql
    allowed = staging_codes(src.entities)
    want = [c for c in (codes or allowed) if c in allowed]
    if len(want) == len(src.entities):
        return sql
    return restrict_staging(sql, want, src.entities)
