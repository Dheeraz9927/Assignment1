"""Cost check in the SQL guard: the planner's estimate (EXPLAIN, nothing executed) is compared with a limit before
the agent's query runs.

The example is the kind of SQL models write: correlated subqueries that read the large invoice_lines table again
for every row. The rewrite reads it once with window functions. Both are run in full here and must return exactly
the same rows, as a multiset: duplicates count, and NULL discounts are compared as values."""

import time
import uuid
from collections import Counter

import pytest

from docassist.agent.audit import ToolContext, read_audit
from docassist.agent.sql_guard import CostEstimate, TooExpensive, check_cost, estimate_cost, validate
from docassist.agent.tools import sql_query
from docassist.db.conn import agent_scoped_conn, planner_conn

FINANCE = ["user:test", "group:all-staff", "group:dept-finance"]

NESTED = """SELECT l.invoice_id, l.product, l.quantity, l.discount
FROM invoice_lines l
WHERE l.quantity * l.unit_price >= (SELECT avg(x.quantity * x.unit_price) FROM invoice_lines x
                                    WHERE x.invoice_id = l.invoice_id)
  AND l.quantity = (SELECT max(y.quantity) FROM invoice_lines y
                    WHERE y.invoice_id = l.invoice_id AND y.product = l.product)
  AND l.invoice_id IN (SELECT z.invoice_id FROM invoice_lines z WHERE z.discount IS NULL)"""

READ_ONCE = """SELECT invoice_id, product, quantity, discount
FROM (SELECT invoice_id, product, quantity, discount, quantity * unit_price AS line_value,
             avg(quantity * unit_price) OVER (PARTITION BY invoice_id) AS invoice_avg,
             max(quantity) OVER (PARTITION BY invoice_id, product) AS max_quantity,
             bool_or(discount IS NULL) OVER (PARTITION BY invoice_id) AS has_undiscounted
      FROM invoice_lines) t
WHERE line_value >= invoice_avg AND quantity = max_quantity AND has_undiscounted"""


def ctx() -> ToolContext:
    return ToolContext(session_id=f"test-{uuid.uuid4().hex[:8]}", user_id="test", principals=FINANCE)


# written by qwen2.5:3b for "lines above their invoice's average, on invoices with an undiscounted line"
MODEL_WROTE = """SELECT il.line_id FROM invoice_lines il JOIN invoices i ON il.invoice_id = i.invoice_id
WHERE il.discount = 0 AND (il.quantity * il.unit_price) > (SELECT AVG(il2.quantity * il2.unit_price)
FROM invoice_lines il2 WHERE il2.invoice_id = i.invoice_id) GROUP BY il.line_id, i.invoice_id"""


def estimate(sql: str, under_rls: bool = False) -> CostEstimate:
    """As the guard does it (agent_planner), or planned as agent_ro under RLS for comparison."""
    q = validate(sql, {"staff", "finance"})
    cm = agent_scoped_conn(["finance", "staff"], 3000) if under_rls else planner_conn()
    with cm as conn, conn.cursor() as cur:
        return estimate_cost(cur, q.sql)


def run_full(sql: str) -> list[tuple]:
    """The whole result, without the tool's row limit, as agent_ro with the finance role (RLS applies)."""
    validate(sql, {"staff", "finance"})  # same guard; only the LIMIT wrapper is skipped
    with agent_scoped_conn(["finance", "staff"], 120_000) as conn:
        return conn.execute(sql).fetchall()


# --------------------------------------------------------------------------- pure
def test_check_cost_names_the_tables_read_more_than_once():
    with pytest.raises(TooExpensive, match="invoice_lines 4 times"):
        check_cost(CostEstimate(200_000, 1, {"invoice_lines": 4, "invoices": 1}), 50_000)
    check_cost(CostEstimate(1_000, 1, {"invoice_lines": 1}), 50_000)  # under the limit
    check_cost(CostEstimate(10**9, 1, {}), 0)  # 0 = check off


# --------------------------------------------------------------------------- database
@pytest.mark.db
def test_planner_sees_the_nested_query_read_the_table_four_times_and_the_rewrite_once(indexed):
    nested, once = estimate(NESTED), estimate(READ_ONCE)
    assert nested.scans["invoice_lines"] == 4 and once.scans["invoice_lines"] == 1
    assert nested.cost > 50_000 > once.cost
    assert nested.cost > 50 * once.cost


@pytest.mark.db
def test_planning_under_rls_would_underestimate_so_the_guard_plans_without_it(indexed):
    # RLS predicates depend on a per-request setting; the planner gives them a default 0.5% selectivity
    assert estimate(MODEL_WROTE).cost > 20 * estimate(MODEL_WROTE, under_rls=True).cost
    assert estimate(MODEL_WROTE, under_rls=True).cost < 50_000 < estimate(MODEL_WROTE).cost


@pytest.mark.db
def test_the_planning_role_cannot_be_used_to_run_a_query(indexed):
    import psycopg

    with planner_conn() as conn, conn.cursor() as cur:
        with pytest.raises(psycopg.errors.SyntaxError):  # one prepared statement: the second never runs
            estimate_cost(cur, "SELECT 1; SELECT base_salary FROM salaries")


@pytest.mark.db
def test_estimating_does_not_run_the_query(indexed):
    t = time.perf_counter()
    estimate(NESTED)
    assert time.perf_counter() - t < 0.5  # the full nested query takes well over a second


@pytest.mark.db
def test_guard_refuses_the_nested_query_and_runs_the_rewrite(indexed):
    c = ctx()
    refused = sql_query(c, sql=NESTED)
    assert refused["decision"] == "denied" and "TooExpensive" in refused["error"]
    assert "invoice_lines 4 times" in refused["error"]  # tells the model how to fix it
    assert sql_query(c, sql=MODEL_WROTE)["decision"] == "denied"  # the model's own correlated query (~0.4 s)
    ok = sql_query(c, sql=READ_ONCE)
    assert ok["decision"] == "allowed" and ok["row_count"] == 200  # the tool's row limit
    assert ok["estimated_cost"] < 50_000
    rows = read_audit(session_id=c.session_id)
    assert sorted(r["decision"] for r in rows) == ["allowed", "denied", "denied"]  # both decisions are in the audit log


@pytest.mark.db
def test_rewrite_returns_exactly_the_same_rows_including_nulls_and_duplicates(indexed):
    nested, once = run_full(NESTED), run_full(READ_ONCE)
    assert Counter(nested) == Counter(once)  # same multiset: every row, as often as it occurs
    assert len(nested) == len(once) > 1000
    assert any(r[3] is None for r in once)  # rows with a NULL discount are in both results
    assert any(n > 1 for n in Counter(once).values())  # and duplicate rows are kept, the same number of times


@pytest.mark.db
def test_ordinary_agent_queries_stay_far_below_the_limit(indexed):
    for sql in ("SELECT name, budget FROM projects ORDER BY budget DESC LIMIT 5",
                "SELECT status, count(*) FROM invoices GROUP BY status",
                "SELECT c.name, sum(i.amount) FROM invoices i JOIN customers c USING (customer_id) GROUP BY c.name",
                "SELECT product, sum(quantity * unit_price) FROM invoice_lines GROUP BY product",
                "SELECT i.invoice_id, sum(l.quantity * l.unit_price) FROM invoices i "
                "JOIN invoice_lines l USING (invoice_id) GROUP BY 1 ORDER BY 2 DESC LIMIT 10"):
        assert estimate(sql).cost < 5_000, sql
