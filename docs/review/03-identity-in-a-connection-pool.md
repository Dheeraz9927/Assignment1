# 3. How Postgres knows the end user behind a pooled role

> The agent connects as agent_ro with row level security. How does Postgres know the real end user when the
> connection comes from a pool under one role? Where is the user set, for example SET LOCAL or a session variable,
> and what stops one request from reading the setting of another request?

## Short answer

- **Postgres does not identify the end user; the application does.** Every pooled connection logs in as the same
  role (`agent_ro` for SQL, `app_reader` for document search). The API authenticates the user, looks up their
  groups and SQL roles on the server, and tells Postgres at the start of each request:
  `SET LOCAL app.sql_roles = 'hr,staff'` (or `app.principals` for documents). The RLS policies read that value
  with `current_setting(...)`.
- **It is `SET LOCAL`, never a session variable.** `SET LOCAL` lasts only until the transaction ends, and every
  request is exactly one transaction. A session-level `SET` would stay on the connection and be inherited by the
  next request that borrows it. I reproduced that leak through PgBouncer in a test (below).
- **What stops one request from seeing another's identity:**
  1. a connection is lent to one request at a time;
  2. the setting disappears when the request's transaction ends;
  3. the pool wipes each connection (`ROLLBACK; RESET ALL`) before reusing it;
  4. if no user is set, the policies return **zero rows** (fail closed);
  5. model-written SQL cannot change the setting, and this is now enforced **by the database itself**, not only
     by the SQL checker (see "What I fixed while answering").
- **Proof:**
  - 320 concurrent requests for 6 users through the app's pool;
  - the same through **PgBouncer in transaction mode**, with all 320 requests on a single Postgres backend;
  - no request ever saw another user's identity or data.

  These tests run in CI.

## The request path

```
HTTP request ─► authenticate the user (prototype: X-User header; production: validated OIDC token)
            ─► principals_for(user), roles_for(principals)   server side, never from the request body or the model
            ─► borrow a pooled connection (logged in as agent_ro)
                 BEGIN READ ONLY;
                 SET LOCAL app.sql_roles = 'hr,staff';      -- ends with this transaction
                 SET LOCAL search_path = biz; SET LOCAL statement_timeout = 3000;
                 <the validated SELECT, sent as one prepared statement>
                 ROLLBACK;                                   -- the setting is gone
            ─► pool reset hook: ROLLBACK; RESET ALL ─► connection back in the pool
```

Code: `set_local`, `scoped_conn`, `reader_conn` and `agent_scoped_conn` in
[docassist/db/conn.py](../../docassist/db/conn.py), and `sql_query` in
[docassist/agent/tools.py](../../docassist/agent/tools.py).

## Why `SET LOCAL` and not a session variable

| | Session `SET` | `SET LOCAL` |
|---|---|---|
| How long it lasts | Until changed or the connection closes | Until the transaction ends |
| Next request on the same connection | **Inherits the previous user** | Starts clean |
| PgBouncer in transaction mode | **Leaks to other clients** (measured below) | Safe |
| A code path forgets to set the user | Runs with someone else's access | Unset, so the policy returns nothing |

The last row matters most. With session variables, a forgotten line of code *gives away* access. With
`SET LOCAL` and fail-closed policies, the same bug *returns nothing*.

## What I fixed while answering

Checking the design against published guidance, I tested the case where the SQL checker is bypassed (a bug in
the checker, or a new SQL trick it misses). **Two routes let model-written SQL relabel itself as HR**:

| Attack (run as `agent_ro` with the user's roles set to `staff`) | Before | After |
|---|---|---|
| `SELECT count(*) FROM salaries WHERE set_config('app.sql_roles','hr',true) IS NOT NULL` | **200 salary rows** | `permission denied for function set_config` |
| `SELECT 1; SET LOCAL app.sql_roles = 'hr'; SELECT count(*) FROM salaries` | **200 salary rows** | `cannot insert multiple commands into a prepared statement` |

The SQL checker already blocked both. The fixes make the database refuse them as well:
1. `REVOKE EXECUTE ON FUNCTION set_config(text, text, boolean) FROM PUBLIC` ([schema.sql](../../docassist/db/schema.sql)).
   Postgres grants this function to everyone by default. The application now sets the user with a `SET LOCAL`
   statement instead, with the value quoted as a literal.
2. The model's SQL is sent as **one prepared statement** (`prepare=True`), so the server rejects a second
   statement.

`test_identity_cannot_be_rewritten_even_with_the_guard_bypassed` runs these attacks directly against the
database, skipping the checker. The legitimate HR query still works.

## Through a real PgBouncer

Most production deployments put PgBouncer in **transaction mode** in front of Postgres. It lends a server
connection for one transaction and does **not** reset it between clients, which is the scenario the question
describes. So I added it ([docker/pgbouncer/](../../docker/pgbouncer/), `docker compose --profile pgbouncer`) and
gave the test database **one** server connection, forcing every client onto the same Postgres backend.

| Test ([tests/test_pgbouncer.py](../../tests/test_pgbouncer.py)) | Result |
|---|---|
| 8 threads × 40 requests, 6 users, app pool → PgBouncer → **1 backend** | Every request saw its own user and its own document count. All 320 ran on the same backend. |
| Client A runs a request with `SET LOCAL`; client B then uses the same backend without setting anything | B sees no user and **0 documents** |
| Control: client A uses a session-level `SET` instead | B, who set nothing, **sees exactly Alice's documents**. This is the leak the question asks about, and the reason the code uses `SET LOCAL` |
| Agent path (`agent_ro`, prepared statement) through PgBouncer | HR sees salaries, staff sees 0, both escalation attacks refused |

## All the evidence

| Guarantee | Test |
|---|---|
| The setting is gone when the request ends (same backend reused) | `test_setting_is_gone_when_the_request_ends` |
| Even a wrong session-level `SET` is wiped by the pool's reset hook | `test_reset_hook_wipes_a_session_level_set` |
| Unset user → 0 documents, 0 chunks, 0 salaries | `test_unset_identity_sees_nothing`, `test_rls_backstop_hides_salaries_without_role` |
| 320 concurrent requests, 6 users, 3 shared connections | `test_concurrent_requests_never_see_each_others_identity` |
| The checker rejects `SET`, `RESET`, `set_config`, `current_setting`, multiple statements | `test_model_sql_cannot_touch_the_identity_setting` and the unsafe-SQL cases in `test_sql_guard.py` |
| The database rejects identity rewrites even without the checker | `test_identity_cannot_be_rewritten_even_with_the_guard_bypassed` |
| The user value is quoted, and only our own setting names are accepted | `test_set_local_quotes_the_value` |
| Everything above holds through PgBouncer in transaction mode | `tests/test_pgbouncer.py` (CI starts PgBouncer and fails if it is missing) |

Tests: [tests/test_pool_isolation.py](../../tests/test_pool_isolation.py),
[tests/test_pgbouncer.py](../../tests/test_pgbouncer.py) and
[tests/test_agent_guardrails.py](../../tests/test_agent_guardrails.py).

## How this compares with published guidance

The recommendations I found, and where this design stands:

| Recommendation | Here |
|---|---|
| Use `SET LOCAL` / transaction-scoped settings; a plain `SET` leaks across pooled clients | Yes, and the leak is reproduced as a control test |
| Wrap every request in a transaction (`SET LOCAL` does nothing outside one) | Yes, one request = one transaction |
| Fail closed when the setting is missing | Yes, tested |
| Don't connect as the table owner or a superuser (they bypass RLS) | Yes, `agent_ro` and `app_reader` are plain, read-only, non-owner roles |
| Only the application may write the identity, never the client | Yes. Now also enforced in the database: `set_config` revoked, one statement per query |
| Keep RLS as a safety net behind application-level filtering | Yes, the permission filter is inside the search SQL, with RLS behind it |
| Test through the real pooler | Yes, PgBouncer 1.26 in transaction mode, in CI |

## Trust boundary and production notes

- **The database trusts the API server.** Only the API holds the `app_reader` and `agent_ro` credentials, and
  both roles are read-only. A fully compromised API could set any user, but only to *read*. Network policy keeps
  those credentials off every other host.
- **Identity in production:** the prototype takes the user from an `X-User` header so the UI can switch users.
  Production validates an Entra ID (OIDC) token at the API and uses the verified `oid` claim. Nothing after that
  point changes.
- **A stronger option for SQL roles:** one database role per business role (`agent_hr`, `agent_finance`, ...)
  with `SET LOCAL ROLE`, so the boundary is a real GRANT rather than a policy expression. I kept the setting for
  document ACLs because users belong to hundreds of groups, and a role per combination does not scale.
- **Why pool at all:** a new connection per request costs **6.6 ms** (p50, local), against **0.9 ms** for a
  pooled, scoped transaction. Over a network with TLS the saving is larger. The tests show isolation holds with
  the pool.

**Sources:**
- [AWS Prescriptive Guidance: row-level security recommendations](https://docs.aws.amazon.com/prescriptive-guidance/latest/saas-multitenant-managed-postgresql/rls.html)
- [PostgreSQL: `SET` (`LOCAL`)](https://www.postgresql.org/docs/current/sql-set.html) and
  [configuration functions (`set_config`)](https://www.postgresql.org/docs/current/functions-admin.html)
- [PgBouncer: pooling modes and features](https://www.pgbouncer.org/features.html)
- [Bytebase: common Postgres row-level-security footguns](https://www.bytebase.com/blog/postgres-row-level-security-footguns/)
- [PlanetScale: RLS sounds great until it isn't](https://planetscale.com/blog/rls-sounds-great-until-it-isnt)
- [django-rls-tenants: connection pooling](https://dvoraj75.github.io/django-rls-tenants/guides/connection-pooling)
