"""Cost accounting: the per-call usage log and the two-period report."""

import math

import pytest

from docassist.usage import compare, summarise

PRICES = {"default": {"input": 1.0, "output": 2.0}, "small": {"input": 1.0, "output": 2.0},
          "big": {"input": 3.0, "output": 6.0}}


def _row(req, path="ask", purpose="answer", model="small", pt=1000, ct=50, cached=False, chunks=5):
    return {"request_id": req, "path": path, "purpose": purpose, "step": 0, "model": model, "prompt_tokens": pt,
            "completion_tokens": ct, "cached": cached, "chunks": chunks}


def test_cached_calls_cost_nothing():
    s = summarise([_row("a"), _row("b", cached=True)], PRICES)
    assert s["cost"] == pytest.approx((1000 * 1 + 50 * 2) / 1e6)
    assert s["cache_share"] == 0.5 and s["paid_calls"] == 1


def test_factors_multiply_to_the_cost_ratio():
    a = summarise([_row(f"r{i}", cached=i % 3 == 0) for i in range(30)] +
                  [_row("g1", path="agent", purpose="agent_step", model="big", chunks=None)] * 2, PRICES)
    b = summarise([_row(f"r{i}", pt=2200, chunks=12) for i in range(33)] +
                  [_row("g1", path="agent", purpose="agent_step", model="big", chunks=None)] * 4, PRICES)
    cmp = compare(a, b)
    assert math.prod(cmp["factors"].values()) == pytest.approx(cmp["cost_ratio"])
    assert sum(cmp["log_shares"].values()) == pytest.approx(1.0)
    assert b["chunks_per_answer"] == 12 and a["agent_calls_per_request"]["mean"] == 2


def test_report_attributes_a_doubling_to_the_factor_that_moved():
    a = summarise([_row(f"r{i}") for i in range(10)], PRICES)
    tokens = summarise([_row(f"r{i}", pt=2000, ct=100) for i in range(10)], PRICES)
    model = summarise([_row(f"r{i}", model="big") for i in range(10)], PRICES)
    retries = summarise([_row(f"r{i}") for i in range(10)] * 2, PRICES)
    cache_lost = summarise([_row(f"r{i}") for i in range(10)], PRICES)
    cache_had = summarise([_row(f"r{i}", cached=i < 5) for i in range(10)], PRICES)

    def top(c):
        return max(c["log_shares"], key=c["log_shares"].get)

    assert top(compare(a, tokens)).startswith("tokens per paid call")
    assert top(compare(a, model)) == "model price mix"
    assert top(compare(a, retries)) == "model calls per request"
    assert top(compare(cache_had, cache_lost)) == "share of calls not served by the cache"
    assert compare(a, tokens)["breakdown"]["path"]["ask"]["share_of_increase"] == pytest.approx(1.0)


@pytest.mark.db
def test_every_answer_and_agent_step_is_logged(indexed, env):
    from docassist.agent.loop import run_agent
    from docassist.answer.llm import FakeLLM
    from docassist.answer.rag import answer_question
    from docassist.db.conn import owner_conn

    a = answer_question("alice", "What is the travel per diem?", answerer="ollama",
                        llm=FakeLLM([{"content": "Not sure [1]."}]))
    rep = run_agent("carol", "How many invoices are there?", llm=FakeLLM([
        {"tool_calls": [{"name": "sql_query", "arguments": {"sql": "SELECT count(*) FROM invoices"}}]},
        {"content": "There are many invoices."}]))
    with owner_conn() as conn:
        ask = conn.execute("SELECT path, purpose, model, chunks FROM llm_usage WHERE request_id = %s",
                           (a.debug["request_id"],)).fetchall()
        agent = conn.execute("SELECT purpose, step FROM llm_usage WHERE request_id = %s ORDER BY step",
                             (rep.session_id,)).fetchall()
    if a.retrieved:
        assert len(ask) == 1 and ask[0][:3] == ("ask", "answer", "fake") and ask[0][3] == len(a.retrieved)
    assert agent == [("agent_step", 0), ("agent_step", 1)]


@pytest.mark.db
def test_a_failed_usage_write_does_not_fail_the_request(indexed, env, monkeypatch, capsys):
    from docassist import usage
    from docassist.answer.llm import FakeLLM
    from docassist.answer.rag import answer_question

    def broken(*a, **k):
        raise RuntimeError("database is gone")

    monkeypatch.setattr("docassist.db.conn.owner_conn", broken)
    usage.record("x", "ask", "answer", "fake", {"prompt_tokens": 1})
    assert "llm_usage write failed" in capsys.readouterr().err
    monkeypatch.undo()
    a = answer_question("alice", "What is the travel per diem?", answerer="ollama", llm=FakeLLM([{"content": "x"}]))
    assert a.answer
