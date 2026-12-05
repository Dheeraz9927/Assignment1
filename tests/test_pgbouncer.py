"""The same identity-isolation guarantees, through a real PgBouncer in transaction-pooling mode.

In transaction mode PgBouncer hands a server connection to a client for one transaction only, and runs no reset
query between clients. docker/pgbouncer/pgbouncer.ini gives the test database ONE server connection per role, so
every client below is forced onto the same Postgres backend.

Runs only when PgBouncer is up:  docker compose --profile pgbouncer up -d pgbouncer
"""

import os
import socket
import threading

import psycopg
import psycopg.sql
import pytest

from docassist.config import get_settings
from docassist.db import conn as dbconn
from docassist.retrieval.acl import principals_for

PGB_PORT = int(os.environ.get("DOCASSIST_PGBOUNCER_PORT", "6432"))
USERS = ["alice", "bob", "carol", "dave", "frank", "heidi"]


def _pgbouncer_up() -> bool:
    try:
        socket.create_connection(("localhost", PGB_PORT), timeout=1).close()
        return True
    except OSError:
        return False


PGB_UP = _pgbouncer_up()
if not PGB_UP and os.environ.get("DOCASSIST_REQUIRE_PGBOUNCER"):  # CI starts PgBouncer, so a skip there is a failure
    raise RuntimeError(f"DOCASSIST_REQUIRE_PGBOUNCER is set but nothing listens on localhost:{PGB_PORT}")

pytestmark = [pytest.mark.db,
              pytest.mark.skipif(not PGB_UP, reason="PgBouncer not running on localhost:6432 "
                                 "(docker compose --profile pgbouncer up -d pgbouncer)")]


def _via_pgbouncer(url: str) -> str:
    host_port, path = url.rsplit("/", 1)
    return host_port.rsplit(":", 1)[0] + f":{PGB_PORT}/{path}"


def visible_docs(principals: list[str]) -> tuple[int, str, int]:
    with dbconn.reader_conn(principals) as conn:
        row = conn.execute("SELECT current_setting('app.principals', true), pg_backend_pid(), "
                           "(SELECT count(*) FROM documents)").fetchone()
    return row[2], row[0], row[1]


@pytest.fixture
def pgbouncer(indexed, monkeypatch):
    """Route the app's pooled roles through PgBouncer: app pool (8 client connections) -> PgBouncer -> 1 backend."""
    expected = {u: visible_docs(principals_for(u))[0] for u in USERS}  # measured directly against Postgres
    dbconn.close_pools()
    s = get_settings()
    monkeypatch.setattr(s, "database_url", _via_pgbouncer(s.database_url))
    monkeypatch.setattr(s, "pool_min", 1)
    monkeypatch.setattr(s, "pool_max", 8)
    yield expected
    dbconn.close_pools()


def client(role_url: str) -> psycopg.Connection:
    """A separate PgBouncer client, as another app server or worker would be."""
    return psycopg.connect(role_url, autocommit=True)


def test_concurrent_users_share_one_backend_without_seeing_each_other(pgbouncer):
    expected = pgbouncer
    assert len(set(expected.values())) > 3
    errors: list[str] = []
    pids: set[int] = set()

    def worker(seed: int) -> None:
        import random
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
    assert len(pids) == 1  # 320 requests, 6 users, 8 client connections: one Postgres backend served them all


def test_set_local_does_not_cross_clients_but_a_session_set_does(pgbouncer):
    """Why the application uses SET LOCAL. Two different PgBouncer clients, A and B, land on the same backend.
    A transaction-local identity is gone for B; a session-level SET is inherited by B, because PgBouncer in
    transaction mode does not reset the server connection between clients."""
    url = get_settings().reader_url
    alice = ",".join(principals_for("alice"))
    a, b = client(url), client(url)
    try:
        with a.transaction():
            a.execute(dbconn.set_local("app.principals", alice))
            pid_a = a.execute("SELECT pg_backend_pid()").fetchone()[0]
        seen, pid_b, n = b.execute("SELECT current_setting('app.principals', true), pg_backend_pid(), "
                                   "(SELECT count(*) FROM documents)").fetchone()
        assert pid_b == pid_a  # same physical connection ...
        assert seen in (None, "") and n == 0  # ... and B inherits nothing: unset, so RLS shows zero documents

        a.execute(psycopg.sql.SQL("SET app.principals = {}").format(alice))  # the mistake: session-level SET
        seen, pid_b, n = b.execute("SELECT current_setting('app.principals', true), pg_backend_pid(), "
                                   "(SELECT count(*) FROM documents)").fetchone()
        assert pid_b == pid_a
        assert seen == alice and n == pgbouncer["alice"]  # B, who set nothing, now sees exactly Alice's documents
    finally:
        a.execute("RESET ALL")
        a.close()
        b.close()


def test_agent_path_through_pgbouncer(pgbouncer):
    """The sql_query execution path (agent_ro, SET LOCAL roles, one prepared statement) works through PgBouncer,
    and the escalation attempts are still refused by the server."""
    with dbconn.agent_scoped_conn(["hr"], 3000) as conn:
        assert conn.execute("SELECT count(*) FROM salaries", prepare=True).fetchone()[0] > 0
    with dbconn.agent_scoped_conn(["staff"], 3000) as conn:
        assert conn.execute("SELECT count(*) FROM salaries", prepare=True).fetchone()[0] == 0
    for attack in ["SELECT count(*) FROM salaries WHERE set_config('app.sql_roles', 'hr', true) IS NOT NULL",
                   "SELECT 1; SET LOCAL app.sql_roles = 'hr'; SELECT count(*) FROM salaries"]:
        with dbconn.agent_scoped_conn(["staff"], 3000) as conn:
            with pytest.raises((psycopg.errors.InsufficientPrivilege, psycopg.errors.SyntaxError)):
                conn.execute(attack, prepare=True)
