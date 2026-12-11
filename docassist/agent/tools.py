"""The agent's two tools. Identity comes from the server-side ToolContext - the model cannot choose a user."""

from __future__ import annotations

import datetime as dt
import decimal

from docassist.agent.audit import ToolContext, audited, write_audit
from docassist.agent.sql_guard import allowed_tables, check_cost, estimate_cost, roles_for, validate
from docassist.config import get_settings
from docassist.db.conn import agent_scoped_conn, planner_conn
from docassist.retrieval.search import search
from docassist.safety import screen, wrap_untrusted


@audited("doc_search")
def doc_search(ctx: ToolContext, query: str, top_k: int = 5) -> dict:
    res = search(ctx.user_id, str(query), top_k=min(int(top_k), 8))
    scr = screen(res.hits, get_settings().injection_screen)
    if scr.withheld:  # logged as its own audit record, next to the doc_search call that retrieved it
        write_audit(ctx, "content_screen", {"query": str(query), "withheld": scr.withheld}, "withheld",
                    "retrieved text looks like instructions to the assistant", len(scr.withheld), 0.0)
    wrap = wrap_untrusted if get_settings().spotlight else (lambda _n, t: t)
    hits = [{"doc_id": h.doc_id, "title": h.title, "text": wrap(h.doc_id, h.text[:600])} for h in scr.kept]
    out = {"results": hits, "row_count": len(hits)}
    if scr.withheld:
        out["withheld"] = len(scr.withheld)
    return out


def _jsonable(v):
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    return v


@audited("sql_query")
def sql_query(ctx: ToolContext, sql: str) -> dict:
    s = get_settings()
    roles = roles_for(ctx.principals)
    q = validate(str(sql), roles, s.sql_row_limit)
    # cost check before anything runs: the planner's estimate over the full tables (an upper bound for this user)
    with planner_conn() as conn, conn.cursor() as cur:
        est = estimate_cost(cur, q.sql)
    check_cost(est, s.sql_max_cost)
    with agent_scoped_conn(sorted(roles), s.sql_timeout_ms) as conn, conn.cursor() as cur:
        # prepare=True sends the query as one prepared statement: the server refuses a second statement
        # ("...; SET LOCAL app.sql_roles = 'hr'") even if the guard were bypassed.
        cur.execute(q.sql, prepare=True)
        cols = [d.name for d in cur.description]
        rows = [[_jsonable(v) for v in r] for r in cur.fetchall()]
    return {"columns": cols, "rows": rows, "row_count": len(rows), "executed_sql": q.sql,
            "estimated_cost": round(est.cost)}


TOOLS = {"doc_search": doc_search, "sql_query": sql_query}


def schema_description(principals: list[str]) -> str:
    allowed = allowed_tables(roles_for(principals))
    if not allowed:
        return "You have no access to business tables."
    return "\n".join(f"- {t}({', '.join(sorted(cols))})" for t, cols in sorted(allowed.items()))


TOOL_SPECS = [
    {"type": "function", "function": {
        "name": "doc_search",
        "description": "Search company documents the current user is allowed to open. Returns titles and text.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "search query"}},
                       "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "sql_query",
        "description": "Run ONE read-only PostgreSQL SELECT against the business tables listed in the system prompt.",
        "parameters": {"type": "object", "properties": {"sql": {"type": "string", "description": "a single SELECT"}},
                       "required": ["sql"]}}},
]
