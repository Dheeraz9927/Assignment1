"""The end user's identity reaches Postgres as a transaction-local setting on a pooled connection.
These tests prove that one request can never observe or inherit another request's setting."""

import random
import threading

import psycopg
import pytest

from docassist.agent.sql_guard import UnsafeQuery, validate
from docassist.config import get_settings
from docassist.db import conn as dbconn
from docassist.retrieval.acl import principals_for

pytestmark = pytest.mark.db

USERS = ["alice", "bob", "carol", "dave", "frank", "heidi"]


@pytest.fixture
def small_pool(indexed, monkeypatch):
    """Force connection reuse: a pool of `n` connections shared by every request."""

    def make(n: int):
        dbconn.close_pools()
        monkeypatch.setattr(get_settings(), "pool_min", 1)
        monkeypatch.setattr(get_settings(), "pool_max", n)
        return dbconn.pool_for(get_settings().reader_url, True)

    yield make
    dbconn.close_pools()


def visible_docs(principals: list[str]) -> tuple[int, str, int]:
    with dbconn.reader_conn(principals) as conn:
        pid = conn.info.backend_pid
        seen = conn.execute("SELECT current_setting('app.principals', true)").fetchone()[0]
        n = conn.execute("SELECT count(*) FROM documents").fetchone()[0]
    return n, seen, pid


def leftover(pool) -> tuple[str | None, int]:
    with pool.connection() as conn:
        v = conn.execute("SELECT current_setting('app.principals', true)").fetchone()[0]
        return v, conn.info.backend_pid


def test_setting_is_gone_when_the_request_ends(small_pool):
    pool = small_pool(1)
    n, seen, pid = visible_docs(principals_for("alice"))
    assert seen == ",".join(principals_for("alice")) and n > 0
    value, pid_after = leftover(pool)
    assert pid_after == pid  # same physical connection was reused ...
    assert value in (None, "")  # ... and it carries nothing from the previous request


def test_reset_hook_wipes_a_session_level_set(small_pool):
    """Even if code wrongly used a session-level SET (is_local => false), the next request does not inherit it."""
    pool = small_pool(1)
    with pool.connection() as conn:
        conn.execute("SET app.principals = 'dept-hr-confidential'")  # session level, on purpose
        conn.commit()
    value, _ = leftover(pool)
    assert value in (None, "")


def test_unset_identity_sees_nothing(small_pool):
    """Fail closed: a request that never set its principals gets zero rows, not everything."""
    pool = small_pool(1)
    with pool.connection() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        assert conn.execute("SELECT count(*) FROM documents").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM chunks").fetchone()[0] == 0


def test_concurrent_requests_never_see_each_others_identity(small_pool):
    small_pool(3)  # 8 threads compete for 3 connections, so connections are constantly handed between users
    expected = {u: visible_docs(principals_for(u))[0] for u in USERS}
    assert len(set(expected.values())) > 3  # users really do see different amounts
    errors: list[str] = []
    pids: set[int] = set()

    def worker(seed: int) -> None:
        rng = random.Random(seed)
        for _ in range(40):
            u = rng.choice(USERS)
            n, seen, pid = visible_docs(principals_for(u))
            pids.add(pid)
            if seen != ",".join(principals_for(u)) or n != expected[u]:
                errors.append(f"{u}: saw {seen!r} and {n} docs, expected {expected[u]}")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors[:5]
    assert len(pids) <= 3  # 320 requests were served by at most 3 physical connections


def test_model_sql_cannot_touch_the_identity_setting():
    for sql in ["SELECT set_config('app.sql_roles', 'hr', false)",
                "SELECT current_setting('app.sql_roles')",
                "SET app.sql_roles = 'hr'",
                "RESET ALL",
                "SELECT * FROM salaries; SET ROLE postgres"]:
        with pytest.raises(UnsafeQuery):
            validate(sql, {"staff", "hr"}, 50)


ESCALATIONS = [
    # one statement that rewrites its own identity before RLS reads it
    "SELECT count(*) FROM salaries WHERE set_config('app.sql_roles', 'hr', true) IS NOT NULL",
    "WITH x AS MATERIALIZED (SELECT set_config('app.sql_roles', 'hr', true)) SELECT count(*) FROM salaries, x",
    # a second statement smuggled after the first
    "SELECT 1; SET LOCAL app.sql_roles = 'hr'; SELECT count(*) FROM salaries",
]


@pytest.mark.parametrize("attack", ESCALATIONS)
def test_identity_cannot_be_rewritten_even_with_the_guard_bypassed(indexed, attack):
    """The database itself refuses, not just the SQL guard: model SQL is executed exactly as the sql_query tool
    executes it (agent_ro, the user's roles set with SET LOCAL, one prepared statement), skipping validate()."""
    with pytest.raises(UnsafeQuery):
        validate(attack, {"staff"}, 50)  # layer 1 catches it ...
    with dbconn.agent_scoped_conn(["staff"], 3000) as conn:  # ... and without layer 1 the server refuses it
        with pytest.raises((psycopg.errors.InsufficientPrivilege, psycopg.errors.SyntaxError)):
            conn.execute(attack, prepare=True)
    with dbconn.agent_scoped_conn(["hr"], 3000) as conn:  # control: the legitimate path still works
        assert conn.execute("SELECT count(*) FROM salaries", prepare=True).fetchone()[0] > 0


def test_set_local_quotes_the_value():
    q = dbconn.set_local("app.principals", "u1,g'; RESET ALL; --")
    assert "'u1,g''; RESET ALL; --'" in q.as_string(None)
    with pytest.raises(ValueError):
        dbconn.set_local("app.x = 'hr'; --", "v")
