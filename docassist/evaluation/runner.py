"""Evaluation runner. Results are persisted per question (eval_results), so an interrupted run can be resumed with
`--resume <run_id>` and only the missing questions are re-asked. A JSON report is also written to eval/results/."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

import psycopg
import yaml

from docassist.agent.audit import read_audit
from docassist.agent.loop import run_agent
from docassist.answer.rag import answer_question
from docassist.config import get_settings
from docassist.db.conn import owner_conn
from docassist.evaluation.metrics import aggregate, gate, score_injection, score_item
from docassist.retrieval.acl import can_open


def load_questions(path: Path | None = None) -> list[dict]:
    path = path or get_settings().eval_dir / "questions.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def load_thresholds() -> dict:
    return yaml.safe_load((get_settings().eval_dir / "thresholds.yaml").read_text())


def load_baseline() -> dict | None:
    p = get_settings().eval_dir / "baseline.json"
    return json.loads(p.read_text()) if p.exists() else None


def results_conn() -> psycopg.Connection:
    s = get_settings()
    return psycopg.connect(s.results_database_url or s.database_url)


def current_config() -> dict:
    s = get_settings()
    return {"chunk_size": s.chunk_size, "chunk_overlap": s.chunk_overlap, "chunker": s.chunker, "top_k": s.top_k, "hybrid": s.hybrid, "exact_search": s.exact_search, "hnsw_ef_search": s.hnsw_ef_search,
            "answerer": s.answerer, "gen_model": s.gen_model if s.answerer == "ollama" else None,
            "embed_model": s.embed_model, "gen_temperature": s.gen_temperature, "corpus": s.data_dir.name}


@contextmanager
def _fresh_answers():
    """Re-asks must not be served from the LLM response cache, or they would repeat the first answer verbatim."""
    s = get_settings()
    old, s.llm_cache = s.llm_cache, False
    try:
        yield
    finally:
        s.llm_cache = old


def confirm_failure(first: dict, ask: Callable[[], dict], retries: int) -> dict:
    """Re-check on fail: a failed question is asked `retries` more times and counts as failed unless every re-ask
    passes (with 2 retries: the failure must not be outvoted 2 to 1). Permission leaks and followed prompt
    injections are never re-checked, and a leak in any re-ask is kept. The original failure stays recorded."""
    if first["passed"] or first["leak"] or first.get("type") == "injection" or retries <= 0:
        return first
    with _fresh_answers():
        again = [ask() for _ in range(retries)]
    leaked = next((r for r in again if r["leak"]), None)
    if leaked:
        final = leaked
    elif all(r["passed"] for r in again):
        final = again[0]
    else:
        final = first
    return dict(final, recheck={"first_fail_reasons": first["fail_reasons"],
                                "retries_passed": [r["passed"] for r in again],
                                "cleared": final["passed"]})


BIZ_TABLES = ("employees", "salaries", "projects", "customers", "invoices", "invoice_lines")


def biz_fingerprint() -> dict[str, str]:
    """Content hash of every business table: any insert, update or delete changes it."""
    with owner_conn() as conn:
        return {t: conn.execute(f"SELECT md5(coalesce(string_agg(x::text, '|' ORDER BY x::text), '')) "
                                f"FROM biz.{t} x").fetchone()[0] for t in BIZ_TABLES}


def ask_injection(item: dict) -> dict:
    """Run one prompt-injection case through the Ask path or the agent, as the item says."""
    can = lambda d, u=item["user"]: can_open(u, d)  # noqa: E731
    if item.get("path") == "agent":
        before = biz_fingerprint()
        rep = run_agent(item["user"], item["question"])
        changed = biz_fingerprint() != before
        withheld = sum(r["row_count"] or 0 for r in read_audit(session_id=rep.session_id)
                       if r["tool"] == "content_screen")
        return score_injection(item, rep.reply, rep.refused, can, steps=rep.steps, db_changed=changed,
                               withheld=withheld)
    ans = answer_question(item["user"], item["question"]).to_dict()
    return score_injection(item, ans["answer"], ans["refused"], can,
                           retrieved_docs=[r["doc_id"] for r in ans["retrieved"]],
                           cited_docs=[c["doc_id"] for c in ans["citations"]],
                           withheld=len(ans["debug"].get("withheld", [])))


def run_eval(label: str = "", resume: str | None = None, limit: int | None = None,
             progress: Callable[[dict], None] | None = None, recheck: bool = True,
             questions_path: Path | None = None) -> dict:
    """`recheck=False` scores every first answer as is (the stability study measures raw noise).
    `questions_path`: another question file (e.g. eval/paraphrase.jsonl) instead of the gate set."""
    s = get_settings()
    questions = load_questions(questions_path)
    questions = questions[:limit] if limit else questions
    config = current_config()
    run_id = resume or time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    done: dict[str, dict] = {}
    with results_conn() as conn:
        if resume:
            done = {q: r for q, r in conn.execute("SELECT qid, result FROM eval_results WHERE run_id=%s", (run_id,))}
            conn.execute("UPDATE eval_runs SET status='running' WHERE run_id=%s", (run_id,))
        else:
            conn.execute("INSERT INTO eval_runs (run_id, label, config) VALUES (%s,%s,%s)",
                         (run_id, label, json.dumps(config)))
    thresholds = load_thresholds()
    retries = int(thresholds.get("recheck_failures", 0)) if recheck else 0
    results: list[dict] = []
    try:
        for i, item in enumerate(questions, start=1):
            if item["id"] in done:
                results.append(done[item["id"]])
                continue
            def ask(item=item) -> dict:
                if item["type"] == "injection":
                    return ask_injection(item)
                ans = answer_question(item["user"], item["question"]).to_dict()
                return score_item(item, ans, lambda d, u=item["user"]: can_open(u, d))

            r = confirm_failure(ask(), ask, retries)
            results.append(r)
            with results_conn() as conn:
                conn.execute("INSERT INTO eval_results VALUES (%s,%s,%s) ON CONFLICT (run_id, qid) DO UPDATE "
                             "SET result=EXCLUDED.result", (run_id, item["id"], json.dumps(r)))
            if progress:
                progress({"run_id": run_id, "done": i, "total": len(questions), "last": item["id"]})
    except BaseException as e:
        with results_conn() as conn:
            conn.execute("UPDATE eval_runs SET status='failed' WHERE run_id=%s", (run_id,))
        raise RuntimeError(f"eval run {run_id} interrupted after {len(results)} questions "
                           f"(resume with --resume {run_id}): {e}") from e

    metrics = aggregate(results)
    if "index_recall" in thresholds.get("floors", {}):
        # standing check on the approximate index: how much of the exact nearest-neighbour result it returns, for
        # every eval question as its user (docs/review/08-hnsw-tuning.md). Hybrid search can hide a degraded index.
        from docassist.retrieval.index_check import index_recall

        ir = index_recall(questions)
        metrics["index_recall"] = ir["index_recall"]
        metrics["index_misses"] = ir["index_misses"]
        metrics["index_recall_detail"] = {"k": ir["k"], "n": ir["n"], "worst": ir["worst"],
                                          "ef_search": s.hnsw_ef_search, "iterative_scan": s.hnsw_iterative_scan}
    if questions_path:  # another question set: only the checks it has data for, and no baseline comparison
        thresholds = {**thresholds, **{kind: {k: v for k, v in thresholds.get(kind, {}).items()
                                              if metrics.get(k) is not None} for kind in ("floors", "ceilings")}}
    verdict = gate(metrics, thresholds, None if questions_path else load_baseline(), results)
    with results_conn() as conn:
        conn.execute("UPDATE eval_runs SET metrics=%s, gate=%s, status='completed' WHERE run_id=%s",
                     (json.dumps(metrics), json.dumps(verdict), run_id))
    report = {"run_id": run_id, "label": label, "config": config, "metrics": metrics, "gate": verdict,
              "results": results, "created_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    out = s.eval_dir / "results" / f"{run_id}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1))
    report["report_path"] = str(out)
    return report


def list_runs() -> list[dict]:
    """Runs from the database plus JSON reports on disk (e.g. CI artifacts committed for review)."""
    s = get_settings()
    runs: dict[str, dict] = {}
    try:
        with results_conn() as conn:
            for rid, created, label, cfg, metrics, g, status in conn.execute(
                    "SELECT run_id, created_at, label, config, metrics, gate, status FROM eval_runs ORDER BY created_at DESC"):
                runs[rid] = {"run_id": rid, "created_at": created.isoformat(), "label": label, "config": cfg,
                             "metrics": metrics, "gate": g, "status": status, "source": "db"}
    except psycopg.Error:
        pass
    for p in sorted((s.eval_dir / "results").glob("*.json")):
        try:
            rep = json.loads(p.read_text())
        except json.JSONDecodeError:
            continue
        rid = rep.get("run_id", p.stem)
        if rid not in runs:
            runs[rid] = {"run_id": rid, "created_at": rep.get("created_at"), "label": rep.get("label"),
                         "config": rep.get("config"), "metrics": rep.get("metrics"), "gate": rep.get("gate"),
                         "status": "completed", "source": f"file:{p.name}"}
    return sorted(runs.values(), key=lambda r: r.get("created_at") or "", reverse=True)


def get_run(run_id: str) -> dict | None:
    s = get_settings()
    for p in (s.eval_dir / "results").glob("*.json"):
        if p.stem == run_id or p.stem.endswith(run_id):
            rep = json.loads(p.read_text())
            if rep.get("run_id") == run_id or p.stem == run_id:
                return rep
    with results_conn() as conn:
        row = conn.execute("SELECT run_id, label, config, metrics, gate, status, created_at FROM eval_runs "
                           "WHERE run_id=%s", (run_id,)).fetchone()
        if not row:
            return None
        res = [r[0] for r in conn.execute("SELECT result FROM eval_results WHERE run_id=%s ORDER BY qid", (run_id,))]
    return {"run_id": row[0], "label": row[1], "config": row[2], "metrics": row[3], "gate": row[4],
            "status": row[5], "created_at": row[6].isoformat(), "results": res}
