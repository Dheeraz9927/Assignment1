"""Database connections.

The owner connection (schema, indexer, bookkeeping) is opened per use. The two query-time roles go through
connection pools, one per role, as they would behind a web server:

  * Postgres only sees the pooled role (app_reader / agent_ro). The end user's identity is resolved by the
    application (from the authenticated request), turned into principals / SQL roles server-side, and handed to
    Postgres with SET LOCAL at the start of the request's transaction. The RLS policies read it with
    current_setting().
  * SET LOCAL means the value lives only until that transaction ends (COMMIT or ROLLBACK). A connection is used
    by one request at a time, and every request is exactly one transaction, so a value can never be seen by the
    next request on the same connection. The pool's reset hook additionally rolls back and runs RESET ALL before a
    connection is reused, and the policies fail closed: unset or empty means no rows.
  * Model-written SQL cannot change the setting, at three levels: the SQL guard rejects SET statements and the
    set_config / current_setting functions; the agent's query is sent as one prepared statement, so a second
    statement such as "; SET LOCAL ..." is refused by the server; and EXECUTE on set_config() is revoked from
    PUBLIC (schema.sql), so a SELECT cannot rewrite the setting mid-query.
"""

from __future__ import annotations

import atexit
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
from pgvector.psycopg import register_vector
from psycopg import sql
from psycopg_pool import ConnectionPool

from docassist.config import get_settings

SCHEMA = Path(__file__).with_name("schema.sql")

_pools: dict[tuple[str, bool], ConnectionPool] = {}
_pools_lock = threading.Lock()


def _connect(url: str, vector: bool = True) -> psycopg.Connection:
    conn = psycopg.connect(url, autocommit=False)
    if vector:
        register_vector(conn)
    return conn


def _reset(conn: psycopg.Connection) -> None:
    """Runs before a connection goes back into the pool: drop any transaction and any session-level setting."""
    conn.rollback()
    conn.autocommit = True
    try:
        conn.execute("RESET ALL")
    finally:
        conn.autocommit = False


def pool_for(url: str, vector: bool) -> ConnectionPool:
    key = (url, vector)
    with _pools_lock:
        pool = _pools.get(key)
        if pool is None or pool.closed:
            s = get_settings()
            pool = ConnectionPool(url, min_size=s.pool_min, max_size=s.pool_max, open=True, reset=_reset,
                                  configure=register_vector if vector else None,
                                  kwargs={"autocommit": False}, name=f"pool-{len(_pools)}")
            _pools[key] = pool
        return pool


def close_pools() -> None:
    with _pools_lock:
        for p in _pools.values():
            p.close()
        _pools.clear()


atexit.register(close_pools)  # CLI processes exit cleanly instead of waiting on the pool's worker threads


@contextmanager
def owner_conn() -> Iterator[psycopg.Connection]:
    """Owner connection: schema management, indexer, eval bookkeeping, audit writes."""
    conn = _connect(get_settings().database_url)
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


_SETTING_NAME = re.compile(r"[a-z_]+\.[a-z_]+")


def set_local(name: str, value: str) -> sql.Composed:
    """SET LOCAL <name> = '<value>'. The name is one of our own constants; the value is quoted as a literal."""
    if not _SETTING_NAME.fullmatch(name):
        raise ValueError(f"not a custom setting name: {name!r}")
    return sql.SQL("SET LOCAL {} = {}").format(sql.SQL(name), sql.Literal(value))


@contextmanager
def scoped_conn(url: str, settings: dict[str, str], vector: bool = True,
                local: tuple[str, ...] = ()) -> Iterator[psycopg.Connection]:
    """One request = one read-only transaction on a pooled connection, with `settings` applied via
    SET LOCAL. Nothing is ever committed; the transaction is rolled back on the way out."""
    with pool_for(url, vector).connection() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                for name, value in settings.items():
                    cur.execute(set_local(name, value))
                for stmt in local:
                    cur.execute(stmt)
            yield conn
        finally:
            conn.rollback()


def directory_conn():
    """Pooled, read-only app_reader transaction with no identity set: for the principals lookup that comes before
    any identity exists. app_reader can read the principals table (no RLS on it), and nothing else unscoped."""
    return scoped_conn(get_settings().reader_url, {})


def reader_conn(principals: list[str]):
    """Query-time connection as app_reader. RLS hides every chunk whose ACL does not intersect `principals`."""
    s = get_settings()
    mode = s.hnsw_iterative_scan if s.hnsw_iterative_scan in ("off", "relaxed_order", "strict_order") else "relaxed_order"
    local = (f"SET LOCAL hnsw.ef_search = {int(s.hnsw_ef_search)}", f"SET LOCAL hnsw.iterative_scan = {mode}")
    if s.exact_search:  # measurement only: skip the approximate HNSW index, rank every visible chunk exactly
        local += ("SET LOCAL enable_indexscan = off",)
    return scoped_conn(s.reader_url, {"app.principals": ",".join(principals)}, local=local)


def agent_scoped_conn(sql_roles: list[str], timeout_ms: int):
    """Query-time connection as agent_ro (SELECT-only grants) with the user's SQL roles for RLS."""
    return scoped_conn(get_settings().agent_url, {"app.sql_roles": ",".join(sorted(sql_roles))}, vector=False,
                       local=("SET LOCAL search_path = biz", f"SET LOCAL statement_timeout = {int(timeout_ms)}"))


def planner_conn():
    """Pooled agent_planner transaction for the SQL cost check (EXPLAIN only; see schema.sql)."""
    return scoped_conn(get_settings().planner_url, {}, vector=False,
                       local=("SET LOCAL search_path = biz", "SET LOCAL statement_timeout = 2000"))


def agent_conn() -> psycopg.Connection:
    """A plain (unpooled) agent_ro connection, used by tests that bypass the guard on purpose."""
    return _connect(get_settings().agent_url, vector=False)


def init_schema(url: str | None = None) -> None:
    sql = SCHEMA.read_text()
    # plain connection: the vector type may not exist yet, so no register_vector here
    with psycopg.connect(url or get_settings().database_url, autocommit=True) as conn:
        conn.execute(sql)
