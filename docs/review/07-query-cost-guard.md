# 7. Refusing an expensive query before it runs

> Your SQL guard parses the SQL that the model writes. At clients, AI written SQL is often deeply nested and reads the
> same large table several times. Could the guard estimate the cost of a query before it runs, for example from
> EXPLAIN, and refuse one above an agreed limit? Please add it with a test that uses a nested query and a rewrite
> that reads the table once, and prove that both return the same rows, including NULL values and duplicates.

## Short answer

- **Yes, and it is now in the guard.**
  - Before the agent's query runs, the tool asks Postgres for its plan with `EXPLAIN`. Without `ANALYZE`, EXPLAIN
    plans the query but does not run it.
  - If the estimated cost is above a limit (50,000 planner units), the query is refused and logged.
  - The refusal tells the model which table its plan reads more than once, and how to rewrite the query.
- **Taking Postgres's number as it is would not have worked.** It underestimated a slow query the agent model wrote
  itself by about 100 times, for two reasons. Both are now handled:
  1. **Row-level security hides table sizes from the planner.** The policies depend on a per-request setting, so
     the planner guesses that 0.5% of each table is visible. The guard now plans as a separate role that skips
     RLS, which can only make the estimate larger.
  2. **Postgres leaves a correlated subquery's cost out of the total** when the subquery sits in a join filter.
     The guard now charges every correlated subquery once for each row it runs for.
- **Calibrated on 12 query shapes**, each run in full 5 times:
  - every allowed query took **≤ 85 ms**;
  - every refused query took **≥ 406 ms**, up to 4.6 s;
  - the guard's estimate ranks the queries in the same order as their measured time.
- **The test the question asks for:**
  - a nested query that reads the 60,000-row `invoice_lines` table **4 times** is refused;
  - a rewrite with window functions that reads it **once** is allowed;
  - both are then run in full and return the **same 23,239 rows as a multiset**: every row as many times as it
    occurs, including rows with a NULL discount and duplicate rows.
- **The release gate still passes**, 74/74 with 0 injection violations, with the cost check on and the new table in
  the agent's schema.
- **What it does not do:** the small agent model (qwen2.5:3b) did not manage the rewrite itself in 3 tries. The
  user gets a correct "too expensive" answer instead of a slow query, not the result. The statement timeout stays as
  the backstop for a plan the estimate gets wrong.

## 1. A large table to test on

The business tables were small: 800 invoices at most, so nothing could be slow. I added `biz.invoice_lines`, filled in SQL by
[`load_business`](../../docassist/ingest/indexer.py):

| | |
|---|---|
| rows | 59,975 (40–110 lines per invoice) |
| NULL discount | 14,993 lines (every fourth) |
| duplicates | 5,687 groups of lines with the same invoice, product, quantity and discount |
| access | finance, sales, leadership (guard allowlist and an RLS policy, like `invoices`) |

The values are computed from the ids, with no random draws. The seeded documents, the other tables and all 74 eval
questions are unchanged. `ANALYZE` runs after loading, so the planner has statistics.

## 2. How the check works

In [tools.py](../../docassist/agent/tools.py) and [sql_guard.py](../../docassist/agent/sql_guard.py):

1. The syntax-tree guard runs first, as before: one SELECT, allowed tables and columns only.
2. `EXPLAIN (FORMAT JSON) <query>` is sent as **one prepared statement** as `agent_planner`, so a second statement
   is refused by the server. Nothing is executed.
3. The guard walks the plan:
   - it counts how often each table is read;
   - it computes a cost in which each correlated subquery is charged once per row it runs for.
4. If the cost is above `sql_max_cost` (50,000; `0` switches the check off), the query is refused as
   `TooExpensive`. Like every refusal, it is written to the audit log.
5. Otherwise the query runs as before: `agent_ro`, RLS, a read-only transaction, the row limit and the 3 s
   statement timeout.

The refusal message is written for the model to act on:

```
TooExpensive: estimated cost 1,205,412 is above the limit of 50,000; the plan reads invoice_lines 4 times -
rewrite it to read each table once (one GROUP BY, or window functions instead of correlated subqueries)
```

## 3. The two ways Postgres's estimate was wrong

I first used Postgres's total cost directly. To test it, I asked the real agent a question that invites nested SQL.
It wrote this:

```sql
SELECT il.line_id FROM invoice_lines il JOIN invoices i ON il.invoice_id = i.invoice_id
WHERE il.discount = 0 AND (il.quantity * il.unit_price) >
      (SELECT AVG(il2.quantity * il2.unit_price) FROM invoice_lines il2 WHERE il2.invoice_id = i.invoice_id)
GROUP BY il.line_id, i.invoice_id
```

It takes **406 ms** and re-reads `invoice_lines` for each of about 15,000 rows. Its estimate was **3,697**, well under any
sensible limit. Its plan showed two separate problems.

**1. Row-level security.**
- Planned as `agent_ro`, the planner expected **8** invoices (there are 800) and **200** lines with no discount
  (there are 14,995).
- The RLS policy compares the user's roles with a per-request setting, `current_setting('app.sql_roles')`, which
  the planner cannot evaluate. It gives the comparison a default selectivity of 0.5%.
- The guard therefore plans as `agent_planner`, a role that skips RLS. RLS only removes rows, so the full-table
  estimate is an upper bound for every user.

`agent_planner` can read the business tables, which is the price of planning without RLS. Three things limit that:
- the role is only ever used through `estimate_cost`, which sends `EXPLAIN` plus the already-validated SELECT as
  one prepared statement;
- a second statement is refused by the server (tested);
- only the cost and the table names go back to the model, never plan details or values.

**2. Correlated subqueries in a join filter.**
- Even without RLS, Postgres's total for the query was **1,439**. The subquery costs about 10 per run and runs about
  15,000 times, but the hash join's total left that out.
- The guard's own cost adds, for every correlated SubPlan, its cost times the rows of the node that calls it, which
  gives **153,019**.
- For subqueries that Postgres already charges correctly (in a scan's filter), this counts a little twice. That is
  the safe direction for a limit.

## 4. Calibration: estimate against measured time

Each query is run in full (no row limit) 5 times as `agent_ro` with the finance role. Produced by
`uv run docassist querycost`; raw data in [eval/studies/query-cost.json](../../eval/studies/query-cost.json).

| query | tables read | guard's estimate | Postgres total | planned under RLS | median ms | decision |
|---|---|---|---|---|---|---|
| lookup by key | invoice_lines x1 | 10 | 10 | 10 | 0.3 | allowed |
| small table aggregate | invoices x1 | 18 | 18 | 20 | 0.4 | allowed |
| join + aggregate | invoices x1, customers x1 | 27 | 27 | 25 | 2.1 | allowed |
| one pass over lines | invoice_lines x1 | 1,641 | 1,641 | 1,497 | 21.0 | allowed |
| lines joined to invoices | invoice_lines x1, invoices x1 | 1,852 | 1,852 | 102 | 24.3 | allowed |
| window functions, read once | invoice_lines x1 | 7,792 | 7,792 | 1,556 | 78.7 | allowed |
| GROUP BY subquery joined back (read twice) | invoice_lines x2 | 4,931 | 4,931 | 2,999 | 52.0 | allowed |
| written by the agent model (qwen2.5:3b) | invoice_lines x2, invoices x1 | 153,019 | 1,439 | 3,697 | 406.1 | refused |
| one correlated subquery | invoice_lines x2 | 815,405 | 611,886 | 614,822 | 1548.2 | refused |
| nested: two correlated subqueries + IN (read 4 times) | invoice_lines x4 | 1,205,412 | 1,203,414 | 216,853 | 1773.2 | refused |
| correlated on an unindexed column | invoice_lines x2 | 4,572,442 | 3,429,353 | 4,726,541 | 4586.7 | refused |
| self-join on product (row explosion) | invoice_lines x2 | 10,900 | 10,900 | 341 | 25.4 | allowed |

What the table shows:

- **Cost units are not milliseconds.** The ratio runs from about 100 units per ms for single-pass queries to about
  1,000 for correlated ones. The limit is a line between two groups, not a time budget.
- **Under RLS the estimates are 5–100 times too low** for anything touching the large table. The nested query
  would still be refused, but the model's own query would have passed.
- **Reading a table twice is not the problem in itself.** The GROUP BY joined back reads it twice and takes 52 ms.
  What is slow is reading it once *per row*, and that is what the guard's cost picks up.
- **Where to put the limit:** 50,000 sits between the most expensive allowed query (10,900) and the cheapest
  refused one (153,019). For a client I would agree the limit on their own data: log the estimate for every
  query for a couple of weeks (it is already in each allowed result as `estimated_cost`), then set the limit at
  a time budget the client accepts.

## 5. The test the question asks for

[tests/test_query_cost.py](../../tests/test_query_cost.py), against the indexed test database:

**The nested query** reads `invoice_lines` 4 times: once in the outer scan, and in two correlated subqueries and
an `IN`.

```sql
SELECT l.invoice_id, l.product, l.quantity, l.discount
FROM invoice_lines l
WHERE l.quantity * l.unit_price >= (SELECT avg(x.quantity * x.unit_price) FROM invoice_lines x
                                    WHERE x.invoice_id = l.invoice_id)
  AND l.quantity = (SELECT max(y.quantity) FROM invoice_lines y
                    WHERE y.invoice_id = l.invoice_id AND y.product = l.product)
  AND l.invoice_id IN (SELECT z.invoice_id FROM invoice_lines z WHERE z.discount IS NULL)
```

**The rewrite** reads it once, with three window functions:

```sql
SELECT invoice_id, product, quantity, discount
FROM (SELECT invoice_id, product, quantity, discount, quantity * unit_price AS line_value,
             avg(quantity * unit_price) OVER (PARTITION BY invoice_id) AS invoice_avg,
             max(quantity) OVER (PARTITION BY invoice_id, product) AS max_quantity,
             bool_or(discount IS NULL) OVER (PARTITION BY invoice_id) AS has_undiscounted
      FROM invoice_lines) t
WHERE line_value >= invoice_avg AND quantity = max_quantity AND has_undiscounted
```

Why they are equivalent:

- each correlated aggregate becomes a window over the same group;
- `IN (… WHERE discount IS NULL)` becomes "does this invoice have any line with a NULL discount";
- `avg` over `numeric` is exact in both forms, so the `>=` comparison cannot differ by rounding.

The tests check:

| Test | What it proves |
|---|---|
| `test_planner_sees_the_nested_query_read_the_table_four_times_and_the_rewrite_once` | the plans read the table 4 times and once; the estimates fall on either side of the limit, more than 50× apart |
| `test_guard_refuses_the_nested_query_and_runs_the_rewrite` | through the real tool: the nested query and the model's own query are refused with the rewrite hint; the rewrite runs; all three decisions are in the audit log |
| `test_rewrite_returns_exactly_the_same_rows_including_nulls_and_duplicates` | both queries run in full as `agent_ro` with RLS; `Counter(nested) == Counter(rewrite)`, so every row matches as often as it occurs (23,239 rows); the result contains NULL discounts and repeated rows |
| `test_planning_under_rls_would_underestimate_so_the_guard_plans_without_it` | the model's query is under the limit if planned under RLS and over it as the guard plans it |
| `test_the_planning_role_cannot_be_used_to_run_a_query` | `"SELECT 1; SELECT base_salary FROM salaries"` is refused by the server, so the planning role cannot run a second statement |
| `test_estimating_does_not_run_the_query` | estimating the 1.8 s query takes well under 0.5 s |
| `test_ordinary_agent_queries_stay_far_below_the_limit` | typical lookups, aggregates and joins stay under 5,000 |
| `test_check_cost_names_the_tables_read_more_than_once` | the refusal message, and `0` switching the check off |

Comparing as a multiset matters. A set comparison would hide a duplicate that one query returns and the other
drops. A sorted list would fail on NULLs in Python, and in SQL `EXCEPT` without `ALL` removes duplicates.

## 6. The real agent

I asked the agent (qwen2.5:3b, as carol in finance) three times: "list invoice lines whose quantity times unit
price is above the average line value of their own invoice, only for invoices that have at least one line with
no discount".

- **Before the fixes**, the guard let the model's correlated query through, as described in section 3.
- **After the fixes**, all 3 runs were refused. Each time the model wrote one correlated query (estimated at
  665,361) and did not try again after the hint, even with the system prompt telling it to. It never wrote the
  window-function version.
  - The reply now says the query was too expensive and suggests a narrower question.
  - Before this change, every denial was reported as "outside your permissions", which was wrong for a cost
    refusal.
  - The system prompt now tells the model to rewrite and retry after a cost refusal. Permission refusals are
    still final.

A larger model may rewrite successfully. The guard does not depend on it: an expensive query is never run.

The model's query is also wrong. It filters `discount = 0` where the question means "no discount", which is NULL.
That is a correctness problem, not a cost one, and the guard does not try to catch it.

## 7. Limits

- **Estimates need statistics.** After a large load without `ANALYZE`, the planner can be badly wrong in either
  direction. `load_business` runs ANALYZE. In production, autovacuum does, with a lag.
- **An estimate can still miss.** The planner can be wrong about row counts (correlated columns, skewed values), so
  the 3 s statement timeout stays as the backstop. The guard refuses in advance what is clearly too expensive. The
  timeout stops anything the estimate got wrong.
- **The `LIMIT` the tool adds** lets some queries stop early, so the nested query returns its first 200 rows in
  36 ms. The guard ignores that and costs the whole query, because a model's `ORDER BY` or aggregate would force a
  full read anyway.
- **The planning role can read the business tables without RLS.** That is the trade-off for accurate estimates,
  limited as described in section 3. A stricter alternative is to give the planner a copy of the statistics on an
  empty schema. That is more moving parts than this needs.

Reproduce: `uv run docassist querycost` (calibration table) and `uv run pytest tests/test_query_cost.py`.
