"""Two simulated traffic periods for the 'the bill doubled' exercise (docs/review/12-cost-doubled.md).

Real model calls (local Ollama), real usage rows; only the traffic is simulated. Each period:
  * asks questions drawn from the gate set's ask questions, with a popular head that repeats (as real traffic does),
  * plus a fixed share of agent requests from five users with different roles,
  * runs with its own settings (the 'release') and a fresh answer cache, so cache hits come only from repeats inside
    the period.
"""

from __future__ import annotations

import random
import tempfile
from collections.abc import Callable
from pathlib import Path

from docassist.config import get_settings

AGENT_REQUESTS = [
    ("carol", "How many invoices are there per status?"),
    ("carol", "What is the total invoiced amount for the five largest customers?"),
    ("bob", "Which customers have the most invoices?"),
    ("alice", "How many employees are in each department?"),
    ("erin", "What is the average base salary by department?"),
    ("dave", "Which projects are currently active?"),
]

# The scenario. "v2" is the release after launch; each change looked harmless on its own.
SCENARIO = {
    "v1": {"settings": {}, "ask": 80, "agent": 8,
           "note": "as shipped: 5 chunks per prompt, greedy decoding (answers cacheable)"},
    "v2": {"settings": {"top_k": 8, "gen_temperature": 0.3}, "ask": 88, "agent": 9,
           "note": "after launch: 8 chunks per prompt 'for better recall', temperature 0.3 'for more natural "
                   "answers' (which silently turns the answer cache off), 10% more traffic"},
    "v2-fixed": {"settings": {"top_k": 5, "gen_temperature": 0.0}, "ask": 88, "agent": 9,
                 "note": "v2 traffic with the first two changes from the report undone"},
}


def traffic(n_ask: int, n_agent: int, seed: int, head: int = 10, head_share: float = 0.15) -> list[tuple[str, str, str]]:
    """(path, user, question). `head_share` of ask requests go to `head` popular questions; the rest are drawn from
    the gate set's ask questions and the paraphrased set (104 questions)."""
    from docassist.config import get_settings
    from docassist.evaluation.runner import load_questions

    pool = [q for q in load_questions() if q.get("path", "ask") == "ask" and q["type"] != "injection"]
    pool += load_questions(get_settings().eval_dir / "paraphrase.jsonl")
    rng = random.Random(seed)
    popular = rng.sample(pool, head)
    out = []
    for _ in range(n_ask):
        q = rng.choice(popular) if rng.random() < head_share else rng.choice(pool)
        out.append(("ask", q["user"], q["question"]))
    out += [("agent", *AGENT_REQUESTS[i % len(AGENT_REQUESTS)]) for i in range(n_agent)]
    rng.shuffle(out)
    return out


def run_period(release: str, seed: int = 5, log: Callable[[str], None] = print) -> dict:
    from docassist.agent.loop import run_agent
    from docassist.answer import llm as llm_mod
    from docassist.answer.rag import answer_question
    from docassist.db.conn import owner_conn

    sc = SCENARIO[release]
    s = get_settings()
    saved = {k: getattr(s, k) for k in ("release", "cache_dir", "llm_cache", *sc["settings"])}
    with owner_conn() as conn:
        conn.execute("DELETE FROM llm_usage WHERE release = %s", (release,))
    try:
        s.release, s.llm_cache = release, True
        s.cache_dir = Path(tempfile.mkdtemp(prefix=f"costsim-{release}-"))
        llm_mod._cache = None  # a fresh answer cache for this period
        for k, v in sc["settings"].items():
            setattr(s, k, v)
        reqs = traffic(sc["ask"], sc["agent"], seed)
        for i, (path, user, q) in enumerate(reqs, 1):
            if path == "ask":
                answer_question(user, q)
            else:
                run_agent(user, q)
            if i % 50 == 0:
                log(f"{release}: {i}/{len(reqs)} requests")
    finally:
        for k, v in saved.items():
            setattr(s, k, v)
        llm_mod._cache = None
    return {"release": release, "requests": len(reqs), **sc}
