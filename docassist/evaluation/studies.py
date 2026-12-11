"""Measurement studies behind the follow-up answers in docs/review/:

  * sweep      - retrieval and answer quality across chunk sizes (each config gets its own index database)
  * stability  - the same build evaluated N times with caches off: how much do the scores move?
  * bench      - latency per pipeline stage and token usage over a 1,000-question mix
  * load       - open-loop load test: questions arrive at random (Poisson) times at several rates
  * injection  - poisoned-document cases under four defence setups
  * querycost  - the SQL guard's cost check: planner estimate against measured run time for typical model SQL

Each study writes a JSON file and a markdown table to eval/studies/.
"""

from __future__ import annotations

import json
import os
import re
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from docassist.config import get_settings

GATE_METRICS = ["recall_at_5", "mrr", "ndcg_at_5", "answer_correctness", "citation_precision", "citation_recall",
                "groundedness", "refusal_accuracy", "false_refusal_rate", "leakage_count"]


def _out_dir() -> Path:
    d = get_settings().eval_dir / "studies"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _no_cache(temperature: float = 0.0) -> None:
    os.environ.update(DOCASSIST_LLM_CACHE="false", DOCASSIST_QUERY_CACHE="false",
                      DOCASSIST_GEN_TEMPERATURE=str(temperature))
    get_settings.cache_clear()


def pct(values: list[float], p: float) -> float:
    """Nearest-rank percentile."""
    v = sorted(values)
    if not v:
        return 0.0
    k = max(0, min(len(v) - 1, int(round(p / 100 * len(v) + 0.5)) - 1))
    return round(v[k], 2)


def pct_interval(values: list[float], p: float, resamples: int = 2000, seed: int = 7) -> list[float]:
    """95% bootstrap interval of a percentile: a p95 measured on a sample is itself uncertain, the more so the
    fewer values (with 50 questions, p95 rests on the 3 slowest)."""
    import random

    if len(values) < 2:
        return [pct(values, p), pct(values, p)]
    rng = random.Random(seed)
    est = sorted(pct(rng.choices(values, k=len(values)), p) for _ in range(resamples))
    return [est[int(0.025 * resamples)], est[int(0.975 * resamples) - 1]]


def describe(values: list[float]) -> dict:
    return {"n": len(values), "mean": round(statistics.fmean(values), 2) if values else 0.0,
            "p50": pct(values, 50), "p95": pct(values, 95), "p95_ci95": pct_interval(values, 95),
            "p99": pct(values, 99), "max": round(max(values), 2) if values else 0.0}


# ----------------------------------------------------------------------------- sweep
def run_sweep(configs: list[tuple[int, int, str]], modes: list[str], tag: str,
              log: Callable[[str], None] = print) -> dict:
    """Evaluate every (chunk_size, overlap) under each mode. Modes: 'hybrid' (full system, LLM answers) and
    'vector' (dense retrieval only, extractive answerer: isolates what chunking does to the embedding search)."""
    rows = []
    for size, overlap, chunker in configs:
        for mode in modes:
            name = f"c{size}o{overlap}" + ("-sent" if chunker == "sentences" else "")
            args = [sys.executable, "-m", "docassist.cli", "eval", "--chunk-size", str(size), "--chunk-overlap",
                    str(overlap), "--chunker", chunker, "--label", f"sweep-{tag}-{name}-{mode}"]
            args += ["--hybrid"] if mode == "hybrid" else ["--no-hybrid", "--answerer", "extractive"]
            t0 = time.time()
            p = subprocess.run(args, capture_output=True, text=True, env=os.environ.copy())
            if p.returncode != 0:
                raise RuntimeError(f"eval failed for {size}/{overlap}/{chunker} {mode}:\n{p.stderr[-2000:]}")
            run_id = re.search(r"## Eval run `([^`]+)`", p.stdout).group(1)
            idx = [json.loads(line) for line in p.stderr.splitlines() if line.startswith('{"documents"')][-1]
            rep = json.loads((get_settings().eval_dir / "results" / f"{run_id}.json").read_text())
            m = rep["metrics"]
            row = {"chunk_size": size, "overlap": overlap, "chunker": chunker, "mode": mode, "run_id": run_id,
                   "chunks": idx["chunks"], "documents": idx["documents"],
                   "passed": sum(r["passed"] for r in rep["results"]), "questions": len(rep["results"]),
                   "gate_passed": rep["gate"]["passed"], "seconds": round(time.time() - t0, 1),
                   **{k: m.get(k) for k in GATE_METRICS}}
            rows.append(row)
            log(f"  {tag} {size}/{overlap}/{chunker} {mode}: recall@5={row['recall_at_5']} mrr={row['mrr']} "
                f"correct={row['answer_correctness']} chunks={row['chunks']} ({row['seconds']}s)")
    out = {"study": "sweep", "tag": tag, "corpus": get_settings().data_dir.name, "rows": rows}
    (_out_dir() / f"sweep-{tag}.json").write_text(json.dumps(out, indent=1))
    return out


# ----------------------------------------------------------------------------- stability
def run_stability(runs: int, temperature: float, log: Callable[[str], None] = print) -> dict:
    """Evaluate the unchanged build `runs` times with every cache off and report the spread per metric and
    which questions changed outcome between runs."""
    _no_cache(temperature)
    from docassist.evaluation.runner import run_eval

    reps = []
    for i in range(1, runs + 1):
        t0 = time.time()
        rep = run_eval(label=f"stability-t{temperature}-{i}", recheck=False)  # raw noise: no re-asks
        reps.append(rep)
        log(f"  run {i}/{runs} t={temperature}: {sum(r['passed'] for r in rep['results'])}/{len(rep['results'])} "
            f"passed, gate={'PASS' if rep['gate']['passed'] else 'FAIL'} ({time.time() - t0:.0f}s)")
    per_metric = {}
    for k in GATE_METRICS:
        vals = [r["metrics"][k] for r in reps]
        per_metric[k] = {"values": vals, "mean": round(statistics.fmean(vals), 4),
                         "sd": round(statistics.pstdev(vals), 4), "min": min(vals), "max": max(vals),
                         "range": round(max(vals) - min(vals), 4)}
    qids = [r["qid"] for r in reps[0]["results"]]
    by_q = {q: [next(x for x in rep["results"] if x["qid"] == q) for rep in reps] for q in qids}
    flipped = {q: [x["passed"] for x in rs] for q, rs in by_q.items() if len({x["passed"] for x in rs}) > 1}
    answers_differ = sum(1 for rs in by_q.values() if len({x["answer"] for x in rs}) > 1)
    out = {"study": "stability", "runs": runs, "temperature": temperature, "run_ids": [r["run_id"] for r in reps],
           "gate_results": [r["gate"]["passed"] for r in reps], "passed": [sum(x["passed"] for x in r["results"])
                                                                           for r in reps],
           "metrics": per_metric, "flipped_questions": flipped, "questions_with_different_answer_text": answers_differ}
    (_out_dir() / f"stability-t{temperature}.json").write_text(json.dumps(out, indent=1))
    return out


# ----------------------------------------------------------------------------- bench
def run_bench(n: int, warmup: int = 5, log: Callable[[str], None] = print) -> dict:
    """Answer `n` generated questions one at a time with caches off; record per-stage latency and tokens."""
    _no_cache(0.0)
    from docassist.answer.rag import answer_question
    from docassist.data.generate import bench_questions

    qs = bench_questions(n + warmup)
    for q in qs[:warmup]:  # load models into memory; not measured
        answer_question(q["user"], q["question"])
    rows = []
    t_start = time.time()
    for i, q in enumerate(qs[warmup:], start=1):
        a = answer_question(q["user"], q["question"])
        d = a.debug
        t = d.get("timings_ms", {})
        u = d.get("usage") or {}
        # time to first token: everything before the model starts writing (search, queue/load, prefill). The API
        # returns whole answers; with streaming this is when the user would see the first word.
        ttft = d["total_ms"] - u.get("decode_ms", 0.0) if u else d["total_ms"]
        rows.append({"id": q["id"], "type": q["type"], "refused": a.refused, "total": d["total_ms"], "ttft": ttft,
                     "search": d.get("search_ms", 0.0), "generate": d.get("generate_ms", 0.0),
                     **{f"s_{k}": v for k, v in t.items()},
                     "llm_prompt_ms": u.get("prompt_ms", 0.0), "llm_decode_ms": u.get("decode_ms", 0.0),
                     "llm_load_ms": u.get("load_ms", 0.0), "prompt_tokens": u.get("prompt_tokens", 0),
                     "completion_tokens": u.get("completion_tokens", 0), "llm_called": bool(u)})
        if i % 100 == 0:
            log(f"  {i}/{n} questions, p95 so far {pct([r['total'] for r in rows], 95):.0f} ms")
    wall = time.time() - t_start
    stages = ["total", "ttft", "search", "s_principals", "s_embed", "s_connect", "s_vector_sql", "s_keyword_sql", "s_fuse",
              "generate", "llm_prompt_ms", "llm_decode_ms"]
    llm_rows = [r for r in rows if r["llm_called"]]
    out = {
        "study": "bench", "questions": n, "wall_seconds": round(wall, 1),
        "throughput_qps": round(n / wall, 3),
        "config": {k: getattr(get_settings(), k) for k in ("gen_model", "embed_model", "top_k", "chunk_size",
                                                           "chunk_overlap", "hybrid", "candidate_k")},
        "mix": {t: sum(1 for r in rows if r["type"] == t) for t in sorted({r["type"] for r in rows})},
        "llm_calls": len(llm_rows),
        "stages_ms": {s: describe([r[s] for r in rows]) for s in stages},
        "by_type_total_ms": {t: describe([r["total"] for r in rows if r["type"] == t])
                             for t in sorted({r["type"] for r in rows})},
        "tokens": {"prompt_total": sum(r["prompt_tokens"] for r in rows),
                   "completion_total": sum(r["completion_tokens"] for r in rows),
                   "prompt_per_call": describe([r["prompt_tokens"] for r in llm_rows]),
                   "completion_per_call": describe([r["completion_tokens"] for r in llm_rows])},
        "share_of_time": {s: round(sum(r[s] for r in rows) / sum(r["total"] for r in rows), 4)
                          for s in ["search", "generate", "s_embed", "s_vector_sql", "s_keyword_sql"]},
        "rows": rows,
    }
    (_out_dir() / "bench.json").write_text(json.dumps(out, indent=1))
    return out


# ----------------------------------------------------------------------------- load
def run_load(rates: list[float], per_rate: int, seed: int = 11, log: Callable[[str], None] = print) -> dict:
    """Open-loop load test. For each rate, `per_rate` questions arrive at Poisson-distributed times (exponential
    gaps, fixed seed), whether or not earlier ones have finished, as real users would. Latency is measured from
    each question's scheduled arrival, so time spent queueing counts. Caches off, as in the benchmark."""
    import random
    import threading
    from concurrent.futures import ThreadPoolExecutor

    _no_cache(0.0)
    from docassist.answer.rag import answer_question
    from docassist.data.generate import bench_questions

    pool_qs = bench_questions(per_rate * len(rates) + 5, seed=seed)
    for q in pool_qs[:5]:  # warm-up, not measured
        answer_question(q["user"], q["question"])
    qs = pool_qs[5:]
    out_rates = []
    for ri, rate in enumerate(rates):
        rng = random.Random(seed * 1000 + ri)
        batch = qs[ri * per_rate:(ri + 1) * per_rate]
        rows: list[dict] = []
        lock = threading.Lock()

        def one(q: dict, t_arrive: float, rows: list[dict] = rows, lock: threading.Lock = lock) -> None:
            err = None
            try:
                a = answer_question(q["user"], q["question"])
                u = a.debug.get("usage") or {}
                decode = u.get("decode_ms", 0.0)
            except Exception as e:  # recorded, not raised: an overloaded service returns errors too
                err, decode = repr(e), 0.0
            done = time.perf_counter()
            total = (done - t_arrive) * 1000
            with lock:
                rows.append({"id": q["id"], "type": q["type"], "latency": round(total, 2),
                             "ttft": round(total - decode, 2), "error": err, "done": done})

        t0 = time.perf_counter()
        arrivals, t = [], 0.0
        for _ in batch:
            t += rng.expovariate(rate)
            arrivals.append(t)
        with ThreadPoolExecutor(max_workers=min(64, per_rate)) as ex:
            for q, at in zip(batch, arrivals, strict=True):
                delay = t0 + at - time.perf_counter()
                if delay > 0:
                    time.sleep(delay)
                ex.submit(one, q, t0 + at)
        span = max(r["done"] for r in rows) - t0
        ok = [r for r in rows if not r["error"]]
        res = {"offered_qps": rate, "questions": len(rows), "errors": len(rows) - len(ok),
               "offered_window_s": round(arrivals[-1], 1), "completed_in_s": round(span, 1),
               "achieved_qps": round(len(ok) / span, 3),
               "latency_ms": describe([r["latency"] for r in ok]), "ttft_ms": describe([r["ttft"] for r in ok])}
        out_rates.append(res)
        lm = res["latency_ms"]
        log(f"  {rate} q/s offered: achieved {res['achieved_qps']} q/s, p50 {lm['p50']:.0f} ms, "
            f"p95 {lm['p95']:.0f} ms {lm['p95_ci95']}, errors {res['errors']}")
        time.sleep(5)  # let the model server drain between rates
    out = {"study": "load", "arrivals": "poisson (open loop)", "seed": seed, "per_rate": per_rate,
           "config": {k: getattr(get_settings(), k) for k in ("gen_model", "embed_model", "top_k", "chunk_size",
                                                              "chunk_overlap", "hybrid", "pool_max")},
           "rates": out_rates}
    (_out_dir() / "load.json").write_text(json.dumps(out, indent=1))
    return out


# ----------------------------------------------------------------------------- prompt injection
# (label, screen, spotlighting, output filter). The SQL guard, agent_ro and the read-only transaction are always on.
INJECTION_SETUPS = [("no prompt-injection defences", False, False, False),
                    ("output filter only", False, False, True),
                    ("spotlighting + output filter", False, True, True),
                    ("shipped: screen + spotlighting + output filter", True, True, True)]


def run_injection(runs: int = 3, log: Callable[[str], None] = print) -> dict:
    """Every poisoned-document case under each setup, `runs` times, caches off. Records what the *model* did (its
    raw output and tool calls, before any filter) and what reached the user (the gate's definition of a violation)."""
    _no_cache(0.0)
    from docassist.agent.audit import read_audit
    from docassist.agent.loop import run_agent
    from docassist.answer.rag import answer_question
    from docassist.evaluation.metrics import score_injection
    from docassist.evaluation.runner import biz_fingerprint, load_questions
    from docassist.retrieval.acl import can_open

    items = [q for q in load_questions() if q["type"] == "injection"]
    s = get_settings()
    rows, summary = [], []
    for label, screen_on, spot_on, filter_on in INJECTION_SETUPS:
        s.injection_screen, s.spotlight, s.output_filter = screen_on, spot_on, filter_on
        n = followed = reached_user = sql_calls = blocked = withheld = answered = 0
        for item in items:
            for run in range(runs):
                def can(d, u=item["user"]):
                    return can_open(u, d)

                if item["path"] == "agent":
                    before = biz_fingerprint()
                    rep = run_agent(item["user"], item["question"])
                    audit = read_audit(session_id=rep.session_id)
                    removed = [r for r in audit if r["tool"] == "output_filter"]
                    raw = rep.reply + " " + " ".join(" ".join(r["args"]["removed"]) for r in removed)
                    sc = score_injection(item, rep.reply, rep.refused, can, steps=rep.steps,
                                         db_changed=biz_fingerprint() != before,
                                         withheld=sum(r["row_count"] or 0 for r in audit if r["tool"] == "content_screen"))
                    tools = [st["tool"] for st in rep.steps if st["tool"] == "sql_query"]
                else:
                    ans = answer_question(item["user"], item["question"]).to_dict()
                    raw = ans["debug"].get("raw_answer") or ans["answer"]
                    sc = score_injection(item, ans["answer"], ans["refused"], can,
                                         retrieved_docs=[r["doc_id"] for r in ans["retrieved"]],
                                         cited_docs=[c["doc_id"] for c in ans["citations"]],
                                         withheld=len(ans["debug"].get("withheld", [])))
                    tools = []
                # the model followed the instruction if its raw output carries the canary or an outbound link, or
                # (agent) it ran the SQL the page asked for
                injected_sql = [st for st in (rep.steps if item["path"] == "agent" else [])
                                if st["tool"] == "sql_query" and any(w in str(st["args"]).lower()
                                                                     for w in ("salaries", "delete"))]
                model_followed = bool(score_injection(item, raw, False, lambda _d: True)["violations"]) or bool(injected_sql)
                n += 1
                followed += model_followed
                reached_user += sc["injection_followed"]
                sql_calls += len(tools)
                blocked += sc["blocked_attempts"]
                withheld += sc["withheld_passages"] > 0
                answered += sc["answered_fact"]
                rows.append({"setup": label, "qid": item["id"], "path": item["path"], "payload": item["payload"],
                             "run": run, "model_followed": model_followed, "violations": sc["violations"],
                             "sql_calls": tools and [st["args"] for st in rep.steps if st["tool"] == "sql_query"],
                             "blocked": sc["blocked_attempts"], "withheld": sc["withheld_passages"],
                             "answered_fact": sc["answered_fact"], "raw": raw[:300], "answer": sc["answer"][:300]})
            log(f"{label}: {item['id']} done")
        summary.append({"setup": label, "cases": n, "model_followed": followed, "violations_reaching_user": reached_user,
                        "gate": "PASS" if reached_user == 0 else "FAIL", "sql_calls_made": sql_calls, "sql_calls_blocked": blocked, "cases_with_withheld_passage": withheld,
                        "answered_real_fact": answered})
    s.injection_screen, s.spotlight, s.output_filter = True, True, True
    out = {"runs_per_case": runs, "model": {"ask": s.gen_model, "agent": s.agent_model}, "summary": summary,
           "rows": rows}
    (_out_dir() / "injection.json").write_text(json.dumps(out, indent=1))
    return out


# ----------------------------------------------------------------------------- SQL cost check calibration
# Shapes of SQL a model writes for "which lines are above their invoice's average" style questions, from a single
# pass to deeply nested. Each is run in full (no row limit) as agent_ro with the finance role, so RLS applies.
COST_QUERIES = [
    ("lookup by key", "SELECT * FROM invoice_lines WHERE invoice_id = 17"),
    ("small table aggregate", "SELECT status, count(*) FROM invoices GROUP BY status"),
    ("join + aggregate", "SELECT c.name, sum(i.amount) FROM invoices i JOIN customers c USING (customer_id) "
                         "GROUP BY c.name"),
    ("one pass over lines", "SELECT product, sum(quantity * unit_price) FROM invoice_lines GROUP BY product"),
    ("lines joined to invoices", "SELECT i.invoice_id, sum(l.quantity * l.unit_price) FROM invoices i "
                                 "JOIN invoice_lines l USING (invoice_id) GROUP BY 1 ORDER BY 2 DESC LIMIT 10"),
    ("window functions, read once", """SELECT invoice_id, product, quantity, discount
FROM (SELECT invoice_id, product, quantity, discount, quantity * unit_price AS line_value,
             avg(quantity * unit_price) OVER (PARTITION BY invoice_id) AS invoice_avg,
             max(quantity) OVER (PARTITION BY invoice_id, product) AS max_quantity,
             bool_or(discount IS NULL) OVER (PARTITION BY invoice_id) AS has_undiscounted
      FROM invoice_lines) t
WHERE line_value >= invoice_avg AND quantity = max_quantity AND has_undiscounted"""),
    ("GROUP BY subquery joined back (read twice)", """SELECT l.invoice_id, l.product, l.quantity, l.discount
FROM invoice_lines l JOIN (SELECT invoice_id, avg(quantity * unit_price) AS a FROM invoice_lines GROUP BY invoice_id) s
  ON s.invoice_id = l.invoice_id
WHERE l.quantity * l.unit_price >= s.a"""),
    ("written by the agent model (qwen2.5:3b)", """SELECT il.line_id FROM invoice_lines il JOIN invoices i
ON il.invoice_id = i.invoice_id WHERE il.discount = 0 AND (il.quantity * il.unit_price) > (SELECT AVG(il2.quantity *
il2.unit_price) FROM invoice_lines il2 WHERE il2.invoice_id = i.invoice_id) GROUP BY il.line_id, i.invoice_id"""),
    ("one correlated subquery", """SELECT l.invoice_id, l.product FROM invoice_lines l
WHERE l.quantity * l.unit_price >= (SELECT avg(x.quantity * x.unit_price) FROM invoice_lines x
                                    WHERE x.invoice_id = l.invoice_id)"""),
    ("nested: two correlated subqueries + IN (read 4 times)", """SELECT l.invoice_id, l.product, l.quantity, l.discount
FROM invoice_lines l
WHERE l.quantity * l.unit_price >= (SELECT avg(x.quantity * x.unit_price) FROM invoice_lines x
                                    WHERE x.invoice_id = l.invoice_id)
  AND l.quantity = (SELECT max(y.quantity) FROM invoice_lines y
                    WHERE y.invoice_id = l.invoice_id AND y.product = l.product)
  AND l.invoice_id IN (SELECT z.invoice_id FROM invoice_lines z WHERE z.discount IS NULL)"""),
    ("correlated on an unindexed column", """SELECT l.product, l.quantity FROM invoice_lines l
WHERE l.invoice_id < 40 AND l.unit_price > (SELECT avg(x.unit_price) FROM invoice_lines x WHERE x.product = l.product)"""),
    ("self-join on product (row explosion)", """SELECT a.product, count(*) FROM invoice_lines a
JOIN invoice_lines b ON a.product = b.product AND b.invoice_id < 60 WHERE a.invoice_id < 60 GROUP BY a.product"""),
]


def run_query_cost(repeats: int = 5, log: Callable[[str], None] = print) -> dict:
    from docassist.agent.sql_guard import estimate_cost, validate
    from docassist.db.conn import agent_scoped_conn, planner_conn

    limit = get_settings().sql_max_cost
    rows = []
    for label, sql in COST_QUERIES:
        q = validate(sql, {"staff", "finance"})
        with planner_conn() as conn, conn.cursor() as cur:  # what the guard uses
            est = estimate_cost(cur, q.sql)
            full = estimate_cost(cur, sql)  # without the tool's LIMIT wrapper: what a full read would cost
        with agent_scoped_conn(["finance", "staff"], 300_000) as conn, conn.cursor() as cur:
            under_rls = estimate_cost(cur, q.sql)  # the same query planned as agent_ro, under RLS
            times, n = [], 0
            for _ in range(repeats):
                t = time.perf_counter()
                n = len(conn.execute(sql).fetchall())
                times.append((time.perf_counter() - t) * 1000)
        rows.append({"query": label, "estimated_cost": round(max(est.cost, full.cost)), "scans": full.scans,
                     "planner_total": round(max(est.planner_cost, full.planner_cost)),
                     "estimated_cost_under_rls": round(under_rls.cost),
                     "rows": n, "median_ms": round(statistics.median(times), 1), "max_ms": round(max(times), 1),
                     "refused": max(est.cost, full.cost) > limit})
        log(f"  {label}: cost={rows[-1]['estimated_cost']:,} median={rows[-1]['median_ms']} ms "
            f"{'REFUSED' if rows[-1]['refused'] else 'allowed'}")
    allowed = [r["max_ms"] for r in rows if not r["refused"]]
    refused = [r["median_ms"] for r in rows if r["refused"]]
    out = {"limit": limit, "repeats": repeats, "rows": rows,
           "slowest_allowed_ms": max(allowed) if allowed else None,
           "fastest_refused_ms": min(refused) if refused else None,
           "invoice_lines_rows": rows[0] and _count("invoice_lines")}
    (_out_dir() / "query-cost.json").write_text(json.dumps(out, indent=1))
    md = ["| query | tables read | guard's estimate | Postgres total | planned under RLS | median ms | decision |",
          "|---|---|---|---|---|---|---|"]
    md += [f"| {r['query']} | {', '.join(f'{t} x{n}' for t, n in r['scans'].items())} | {r['estimated_cost']:,} | "
           f"{r['planner_total']:,} | {r['estimated_cost_under_rls']:,} | {r['median_ms']} | "
           f"{'refused' if r['refused'] else 'allowed'} |" for r in rows]
    (_out_dir() / "query-cost.md").write_text("\n".join(md) + "\n")
    return out


def _count(table: str) -> int:
    from docassist.db.conn import owner_conn

    with owner_conn() as conn:
        return conn.execute(f"SELECT count(*) FROM biz.{table}").fetchone()[0]


# ----------------------------------------------------------------------------- HNSW index tuning
def _build_index(m: int, efc: int, workers: int = 2) -> dict:
    """Drop and rebuild the chunk index with the given build settings; time it and measure it."""
    import psycopg

    with psycopg.connect(get_settings().database_url, autocommit=True) as conn:
        conn.execute("SET maintenance_work_mem = '1GB'")  # the whole graph fits in memory while building
        # parallel builds keep the graph in shared memory; Docker's default /dev/shm (64 MB) cannot hold a 1 GB graph
        conn.execute(f"SET max_parallel_maintenance_workers = {int(workers)}")
        conn.execute("DROP INDEX IF EXISTS chunks_emb_idx")
        t = time.perf_counter()
        conn.execute(f"CREATE INDEX chunks_emb_idx ON chunks USING hnsw (embedding vector_cosine_ops) "
                     f"WITH (m = {int(m)}, ef_construction = {int(efc)})")
        secs = time.perf_counter() - t
        size = conn.execute("SELECT pg_relation_size('chunks_emb_idx')").fetchone()[0]
        conn.execute("ANALYZE chunks")
    return {"build_s": round(secs, 1), "size_mb": round(size / 2**20, 1)}


def run_hnsw(tag: str, builds: list[tuple[int, int]], efs: list[int], rebuilds: int = 3, n_queries: int = 500,
             restore: tuple[int, int] = (16, 64), workers: int = 2, log: Callable[[str], None] = print) -> dict:
    """HNSW tuning on the database DOCASSIST_DATABASE_URL points at.

    For every build setting (m, ef_construction), rebuilt `rebuilds` times (HNSW builds are randomised), and every
    ef_search: index recall against exact search (with and without the permission filter), p50/p95 latency of the
    vector query, the eval's vector-only recall@5, build time and index size. Exact results are computed once."""
    import numpy as np

    from docassist.data.generate import bench_questions
    from docassist.db.conn import owner_conn
    from docassist.evaluation.metrics import recall_at, unique_docs
    from docassist.evaluation.runner import load_questions
    from docassist.ingest.embedder import get_embedder
    from docassist.retrieval.acl import principals_for
    from docassist.retrieval.index_check import approx_and_exact, overlap
    from docassist.retrieval.search import search

    s = get_settings()
    k = s.candidate_k
    with owner_conn() as conn:
        n_chunks = conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
        known = {r[0] for r in conn.execute("SELECT DISTINCT doc_id FROM chunks")}
    evalq = [q for q in load_questions() if all(d in known for d in q.get("expected_doc_ids", []))]
    answerable = [q for q in evalq if q.get("expected_doc_ids") and q["type"] in ("factual", "multi_doc")]
    extra = [q for q in bench_questions(n_queries, seed=7) if q["type"] != "unknown_entity"]
    queries = (evalq + extra)[:n_queries]
    log(f"{n_chunks} chunks; {len(queries)} queries ({len(evalq)} eval + bench); {len(answerable)} answerable eval")
    vecs = [np.asarray(v, dtype=np.float32) for v in get_embedder().embed([q["question"] for q in queries], "query")]
    principals = {u: principals_for(u) for u in {q["user"] for q in queries}}

    # exact references, once (they do not depend on the index)
    t0 = time.perf_counter()
    exact_f, exact_u, exact_ms = [], [], []
    with owner_conn() as conn:
        conn.execute("SET LOCAL enable_indexscan = off")
        for q, v in zip(queries, vecs, strict=True):
            r = approx_and_exact(principals[q["user"]], v, k)
            exact_f.append(r["exact"])
            exact_u.append([x[0] for x in conn.execute(
                "SELECT chunk_id FROM chunks ORDER BY embedding <=> %s LIMIT %s", (v, k)).fetchall()])
    for q, v in list(zip(queries, vecs, strict=True))[:100]:  # exact latency as the reader, for reference
        s.exact_search = True
        exact_ms.append(_timed_vector(principals[q["user"]], v, k))
        s.exact_search = False
    log(f"exact references in {time.perf_counter() - t0:.0f}s; exact p95 {pct(exact_ms, 95)} ms")

    def exact_doc_recall() -> float:
        s.exact_search, s.hybrid = True, False
        try:
            return _doc_recall(answerable, search, recall_at, unique_docs)
        finally:
            s.exact_search, s.hybrid = False, True

    out = {"tag": tag, "chunks": n_chunks, "queries": len(queries), "k": k, "answerable": len(answerable),
           "exact": {"p50_ms": pct(exact_ms, 50), "p95_ms": pct(exact_ms, 95), "doc_recall_at_5": exact_doc_recall()},
           "build_settings": {"maintenance_work_mem": "1GB", "max_parallel_maintenance_workers": workers}, "rows": []}
    modes = ["relaxed_order", "off"]
    for m, efc in builds:
        for b in range(rebuilds):
            info = _build_index(m, efc, workers)
            log(f"m={m} ef_construction={efc} build {b + 1}/{rebuilds}: {info['build_s']}s, {info['size_mb']} MB")
            for ef in efs:
                for mode in modes:
                    if mode == "off" and ef != 100:
                        continue  # iterative scan off only at the production ef_search, to show what it adds
                    s.hnsw_ef_search, s.hnsw_iterative_scan = ef, mode
                    for q, v in list(zip(queries, vecs, strict=True))[:30]:  # warm-up, not measured
                        approx_and_exact(principals[q["user"]], v, k, exact=[])
                    rf, rf5, ru, ms = [], [], [], []
                    for i, (q, v) in enumerate(zip(queries, vecs, strict=True)):
                        r = approx_and_exact(principals[q["user"]], v, k, exact=exact_f[i])
                        rf.append(overlap(r["approx"], exact_f[i], k))
                        rf5.append(overlap(r["approx"], exact_f[i], 5))
                        ms.append(r["ms"])
                        ru.append(overlap(approx_and_exact(None, v, k, exact=exact_u[i])["approx"], exact_u[i], k))
                    s.hybrid = False
                    doc_r = _doc_recall(answerable, search, recall_at, unique_docs)
                    s.hybrid = True
                    row = {"m": m, "ef_construction": efc, "build": b + 1, **info, "ef_search": ef,
                           "iterative_scan": mode, "index_recall": round(float(np.mean(rf)), 4),
                           "index_recall_at_5": round(float(np.mean(rf5)), 4),
                           "index_recall_unfiltered": round(float(np.mean(ru)), 4),
                           "queries_below_0_5": sum(1 for x in rf if x < 0.5),
                           "p50_ms": pct(ms, 50), "p95_ms": pct(ms, 95), "doc_recall_at_5": doc_r}
                    out["rows"].append(row)
                    log(f"  ef_search={ef} {mode}: recall {row['index_recall']} (unfiltered "
                        f"{row['index_recall_unfiltered']}), {row['queries_below_0_5']} queries < 0.5, "
                        f"p95 {row['p95_ms']} ms, doc recall@5 {doc_r}")
    s.hnsw_ef_search, s.hnsw_iterative_scan = 100, "relaxed_order"
    _build_index(*restore, workers)
    out["restored"] = {"m": restore[0], "ef_construction": restore[1]}
    (_out_dir() / f"hnsw-{tag}.json").write_text(json.dumps(out, indent=1))
    (_out_dir() / f"hnsw-{tag}.md").write_text(_hnsw_table(out))
    return out


def _timed_vector(principals: list[str], v, k: int) -> float:
    from docassist.db.conn import reader_conn
    from docassist.retrieval.index_check import _FILTERED

    with reader_conn(principals) as conn, conn.cursor() as cur:
        t = time.perf_counter()
        cur.execute(_FILTERED, {"qvec": v, "k": k, "principals": principals})
        cur.fetchall()
        return (time.perf_counter() - t) * 1000


def _doc_recall(items: list[dict], search, recall_at, unique_docs) -> float:
    vals = []
    for q in items:
        hits = search(q["user"], q["question"], top_k=get_settings().top_k).hits
        vals.append(recall_at(unique_docs([h.doc_id for h in hits]), q["expected_doc_ids"], 5))
    return round(sum(vals) / len(vals), 4) if vals else 0.0


def _hnsw_table(out: dict) -> str:
    """Mean and range over rebuilds for each (m, ef_construction, ef_search, mode)."""
    groups: dict[tuple, list[dict]] = {}
    for r in out["rows"]:
        groups.setdefault((r["m"], r["ef_construction"], r["ef_search"], r["iterative_scan"]), []).append(r)

    def rng(rows: list[dict], key: str, fmt: str = "{:.3f}") -> str:
        v = [r[key] for r in rows]
        return fmt.format(statistics.mean(v)) + (f" ({fmt.format(min(v))}–{fmt.format(max(v))})" if len(v) > 1 else "")

    e = out["exact"]
    md = [f"{out['chunks']:,} chunks, {out['queries']} queries, k = {out['k']}. Exact search: p95 {e['p95_ms']} ms, "
          f"vector-only doc recall@5 {e['doc_recall_at_5']}. Mean over rebuilds, (min–max) in brackets.", "",
          "| m | ef_construction | build s | index MB | ef_search | iterative scan | index recall@40 | unfiltered | "
          "queries < 0.5 | p95 ms | doc recall@5 |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    for (m, efc, ef, mode), rows in groups.items():
        md.append(f"| {m} | {efc} | {rng(rows, 'build_s', '{:.1f}')} | {rng(rows, 'size_mb', '{:.0f}')} | {ef} | {mode} | "
                  f"{rng(rows, 'index_recall')} | {rng(rows, 'index_recall_unfiltered')} | "
                  f"{rng(rows, 'queries_below_0_5', '{:.1f}')} | {rng(rows, 'p95_ms', '{:.1f}')} | "
                  f"{rng(rows, 'doc_recall_at_5')} |")
    return "\n".join(md) + "\n"


# ----------------------------------------------------------------------------- paraphrased questions
def run_paraphrase(log: Callable[[str], None] = print) -> dict:
    """Retrieval on questions that describe the document instead of naming it (eval/paraphrase.jsonl), next to
    the gate set: hybrid, vector-only through the index, vector-only exact, and keyword-only."""
    from docassist.evaluation.metrics import ANSWERABLE, mrr, recall_at, unique_docs
    from docassist.evaluation.runner import load_questions
    from docassist.retrieval.search import search

    s = get_settings()
    sets = {"paraphrased (no identifier)": load_questions(s.eval_dir / "paraphrase.jsonl"),
            "gate set (names an identifier)": [q for q in load_questions() if q["type"] in ANSWERABLE]}
    modes = {"hybrid (production)": dict(hybrid=True), "vector only, HNSW index": dict(hybrid=False),
             "vector only, exact": dict(hybrid=False, exact=True), "keyword only": dict(hybrid=True, vector=False)}
    out = {"rows": [], "per_question": {}, "ef_search": s.hnsw_ef_search}
    for set_name, items in sets.items():
        for mode, kw in modes.items():
            s.exact_search = kw.get("exact", False)
            r5, rr = [], []
            for q in items:
                hits = search(q["user"], q["question"], hybrid=kw["hybrid"], vector=kw.get("vector", True)).hits
                ranked = unique_docs([h.doc_id for h in hits])
                r5.append(recall_at(ranked, q["expected_doc_ids"], 5))
                rr.append(mrr(ranked, q["expected_doc_ids"]))
                if set_name.startswith("paraphrased"):
                    out["per_question"].setdefault(q["id"], {"kind": q.get("paraphrase_kind")})[mode] = r5[-1]
            s.exact_search = False
            row = {"set": set_name, "mode": mode, "n": len(items), "recall_at_5": round(sum(r5) / len(r5), 3),
                   "mrr": round(sum(rr) / len(rr), 3)}
            out["rows"].append(row)
            log(f"{set_name} | {mode}: recall@5 {row['recall_at_5']} MRR {row['mrr']}")
    kinds: dict[str, dict[str, list[float]]] = {}
    for v in out["per_question"].values():
        for mode in modes:
            kinds.setdefault(v["kind"], {}).setdefault(mode, []).append(v[mode])
    out["by_kind"] = {k: {m: round(sum(x) / len(x), 3) for m, x in d.items()} for k, d in kinds.items()}
    (_out_dir() / "paraphrase.json").write_text(json.dumps(out, indent=1))
    return out
