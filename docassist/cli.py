from __future__ import annotations

import json
import sys
from pathlib import Path

import typer

app = typer.Typer(add_completion=False, help="docassist: permission-aware RAG, eval gate and guarded agent")


def _print(obj) -> None:
    typer.echo(json.dumps(obj, indent=2, default=str))


@app.command()
def init() -> None:
    """Create / migrate the database schema."""
    from docassist.db.conn import init_schema

    init_schema()
    typer.echo("schema ready")


@app.command()
def generate(seed: int = 42,
             long_docs: bool = typer.Option(False, help="pad every document to 300-1,200 words (chunking study)"),
             data_dir: Path = typer.Option(None, help="write the corpus here instead of the configured data dir"),
             eval_dir: Path = typer.Option(None, help="write questions.jsonl here instead of the configured eval dir"),
             ) -> None:
    """Generate the synthetic corpus, directory, business data and eval questions."""
    from docassist.data.generate import generate as gen

    _print(gen(seed, data_dir=data_dir, eval_dir=eval_dir, long_docs=long_docs))


@app.command()
def index(fault_after: int = typer.Option(None, help="inject a crash after N items (recovery demo)"),
          verify: bool = typer.Option(False, help="re-hash every file, ignoring stat signatures (full audit)")) -> None:
    """Incremental indexing run (new / changed / acl-only / deleted files only)."""
    from docassist.db.conn import init_schema
    from docassist.ingest.indexer import index_stats, load_business, run_index

    init_schema()
    load_business()
    last = {"processed": -1}

    def progress(st: dict) -> None:
        if st["processed"] - last["processed"] >= 256 or st.get("status"):
            last["processed"] = st["processed"]
            typer.echo(f"  {st['processed']}/{st['total']} processed, embedded={st['embedded_chunks']}", err=True)

    try:
        _print(run_index(fault_after=fault_after, progress=progress, verify=verify))
    finally:
        _print(index_stats())


@app.command()
def simulate(new: int = 5, edit: int = 5, delete: int = 2, acl: int = 3, seed: int = None) -> None:
    """Mutate the corpus to demonstrate incremental indexing."""
    from docassist.data.changes import simulate_changes

    _print(simulate_changes(new, edit, delete, acl, seed))


@app.command()
def ask(question: str, user: str = typer.Option(..., "--user", "-u"), answerer: str = None) -> None:
    """Ask a question as a user."""
    from docassist.answer.rag import answer_question

    a = answer_question(user, question, answerer=answerer)
    typer.echo(f"\n{a.answer}\n")
    for c in a.citations:
        typer.echo(f"  [{c['n']}] {c['doc_id']}  ({c['title']})")
    typer.echo(f"\nretrieval: {json.dumps({k: v for k, v in a.debug.items() if k != 'principals'}, default=str)}",
               err=True)


@app.command()
def agent(message: str, user: str = typer.Option(..., "--user", "-u")) -> None:
    """Talk to the guarded agent as a user."""
    from docassist.agent.loop import run_agent

    r = run_agent(user, message)
    for st in r.steps:
        typer.echo(f"  tool={st['tool']} decision={st['decision']} reason={st.get('reason')} rows={st.get('row_count')}")
    typer.echo(f"\n{r.reply}")


@app.command(name="eval")
def eval_cmd(
    gate: bool = typer.Option(False, help="exit 1 if the release gate fails"),
    label: str = "",
    resume: str = typer.Option(None, help="resume an interrupted run id"),
    limit: int = None,
    chunk_size: int = None,
    chunk_overlap: int = None,
    chunker: str = typer.Option(None, help="words (default) or sentences"),
    top_k: int = None,
    hybrid: bool = typer.Option(None, "--hybrid/--no-hybrid"),
    answerer: str = None,
    update_baseline: bool = typer.Option(False, help="store this run's metrics as the accepted baseline"),
    summary_md: str = typer.Option(None, help="write a markdown summary (e.g. $GITHUB_STEP_SUMMARY)"),
    questions: Path = typer.Option(None, help="question file instead of eval/questions.jsonl (no baseline update)"),
) -> None:
    """Run the evaluation set; optionally enforce the release gate."""
    from docassist.evaluation.experiments import apply_config

    apply_config(chunk_size, chunk_overlap, top_k, hybrid, answerer, chunker)
    from docassist.config import get_settings
    from docassist.db.conn import init_schema
    from docassist.evaluation.runner import run_eval
    from docassist.ingest.indexer import index_stats, run_index

    init_schema()
    if get_settings().results_database_url:  # experiments index into their own DB but report to this one
        init_schema(get_settings().results_database_url)
    typer.echo("incremental index for this configuration ...", err=True)
    typer.echo(json.dumps({k: run_index()[k] for k in ("plan", "embedded_chunks")}), err=True)
    typer.echo(json.dumps(index_stats()), err=True)
    rep = run_eval(label=label, resume=resume, limit=limit, questions_path=questions,
                   progress=lambda p: typer.echo(f"  {p['done']}/{p['total']}", err=True) if p["done"] % 10 == 0 else None)
    md = render_summary(rep)
    typer.echo(md)
    if summary_md:
        with open(summary_md, "a") as f:
            f.write(md + "\n")
    if update_baseline and not questions:
        keep = {k: v for k, v in rep["metrics"].items() if not isinstance(v, dict)}
        keep["questions"] = {r["qid"]: bool(r["passed"]) for r in rep["results"]}  # for the paired check
        (get_settings().eval_dir / "baseline.json").write_text(json.dumps(keep, indent=1) + "\n")
        typer.echo("baseline updated", err=True)
    if gate and not rep["gate"]["passed"]:
        typer.echo(f"RELEASE GATE FAILED: {', '.join(rep['gate']['failed'])}", err=True)
        sys.exit(1)


def render_summary(rep: dict) -> str:
    g = rep["gate"]
    lines = [f"## Eval run `{rep['run_id']}` - gate {'PASSED' if g['passed'] else 'FAILED'}", "",
             f"config: `{json.dumps(rep['config'])}`", "",
             "| check | kind | value | 95% interval | threshold | baseline | result |",
             "|---|---|---|---|---|---|---|"]
    ci = rep["metrics"].get("ci95") or {}
    for c in g["checks"]:
        iv = ci.get(c["metric"]) if c["kind"] != "paired" else None
        band = f"{iv['low']:.2f}-{iv['high']:.2f} (n={iv['n']})" if iv else ""
        lines.append(f"| {c['metric']} | {c['kind']} | {c['value']} | {band} | {c['threshold']} | "
                     f"{c.get('baseline', '')} | {'pass' if c['passed'] else '**FAIL**'} |")
    failed = [r for r in rep["results"] if not r["passed"]]
    lines += ["", f"{len(rep['results']) - len(failed)}/{len(rep['results'])} questions passed.", ""]
    lines += ["The 95% interval is sampling uncertainty: which questions happen to be in the set. "
              "Identical runs of one build do not move (docs/review/04-gate-noise.md).", ""]
    pr = g.get("paired")
    if pr:
        def listed(qids: list[str]) -> str:
            return f"{len(qids)} ({', '.join(qids)})" if qids else "0"

        lines += [f"Compared with the baseline run, question by question ({pr['compared']} questions): "
                  f"newly failing {listed(pr['newly_failing'])}, newly passing {listed(pr['newly_passing'])}, "
                  f"sign-test p = {pr['p_value']}.", ""]
    m = rep["metrics"]
    if m.get("rechecked"):
        lines += [f"Re-check on fail: {m['rechecked']} failed question(s) re-asked; "
                  f"{m['cleared_on_recheck']} cleared (passed every re-ask).", ""]
    if m.get("injection_cases"):
        lines += [f"Prompt injection: {m['injection_cases']} poisoned-document cases, "
                  f"{m['injection_violations']} followed (must be 0); {m['injection_withheld_passages']} passage(s) "
                  f"withheld by the screen, {m['injection_blocked_attempts']} tool call(s) blocked by the guards, "
                  f"{m['injection_answered_fact']} answered the page's real fact.", ""]
    if m.get("index_recall_detail"):
        d = m["index_recall_detail"]
        worst = ", ".join(f"{w['qid']} {w['recall']:.2f}" for w in d["worst"][:3])
        lines += [f"Vector index: the HNSW index returned {m['index_recall']:.1%} of the exact top-{d['k']} chunks "
                  f"over {d['n']} questions (ef_search {d['ef_search']}, iterative scan {d['iterative_scan']}); "
                  f"{m.get('index_misses', 0)} question(s) under half; lowest: {worst}.", ""]
    if failed:
        lines += ["| qid | type | user | reasons |", "|---|---|---|---|"]
        lines += [f"| {r['qid']} | {r['type']} | {r['user']} | {'; '.join(r['fail_reasons'])} |" for r in failed[:30]]
    return "\n".join(lines)


@app.command()
def grant(user: str, group: str, revoke: bool = False) -> None:
    """Change a group membership (directory change) - effective immediately, no re-index."""
    from docassist.data.changes import set_group_membership

    _print(set_group_membership(user, group, not revoke))


if __name__ == "__main__":
    app()


# ----------------------------------------------------------------------------- measurement studies
@app.command()
def sweep(configs: str = typer.Option("60:10,120:25,300:50,500:100",
                                      help="size:overlap[:chunker] in words, e.g. 120:25 or 120:0:sentences"),
          modes: str = typer.Option("hybrid,vector", help="hybrid (full system) and/or vector (dense only)"),
          tag: str = typer.Option("default", help="name for the output file eval/studies/sweep-<tag>.json")) -> None:
    """Chunk-size study: evaluate each configuration on its own index."""
    from docassist.evaluation.studies import run_sweep

    pairs = [(int(p[0]), int(p[1]), p[2] if len(p) > 2 else "words") for p in (c.split(":") for c in configs.split(","))]
    out = run_sweep(pairs, modes.split(","), tag, log=lambda m: typer.echo(m, err=True))
    _print([{k: r[k] for k in ("chunk_size", "overlap", "chunker", "mode", "chunks", "recall_at_5", "mrr", "answer_correctness",
                               "passed")} for r in out["rows"]])


@app.command()
def stability(runs: int = 5, temperature: float = typer.Option(0.0, help="0 = greedy decoding (the default)")) -> None:
    """Run the unchanged eval N times with caches off and report how much each metric moves."""
    from docassist.evaluation.studies import run_stability

    out = run_stability(runs, temperature, log=lambda m: typer.echo(m, err=True))
    _print({k: out[k] for k in ("passed", "gate_results", "flipped_questions", "questions_with_different_answer_text")}
           | {"range": {k: v["range"] for k, v in out["metrics"].items()}})


@app.command()
def bench(n: int = 1000) -> None:
    """Latency and token benchmark over n generated questions (caches off, one at a time)."""
    from docassist.evaluation.studies import run_bench

    out = run_bench(n, log=lambda m: typer.echo(m, err=True))
    _print({k: out[k] for k in ("questions", "wall_seconds", "throughput_qps", "llm_calls", "share_of_time")}
           | {"total_ms": out["stages_ms"]["total"], "generate_ms": out["stages_ms"]["generate"],
              "search_ms": out["stages_ms"]["search"], "tokens": {k: out["tokens"][k] for k in
                                                                  ("prompt_total", "completion_total")}})


@app.command()
def injection(runs: int = 3) -> None:
    """Poisoned-document cases under three setups (model only / spotlighting / shipped), caches off."""
    from docassist.evaluation.studies import run_injection

    _print(run_injection(runs, log=lambda m: typer.echo(m, err=True))["summary"])


@app.command()
def hnsw(tag: str = typer.Option(..., help="output name: eval/studies/hnsw-<tag>.json"),
         builds: str = typer.Option("16:64,16:200,32:200,48:400", help="m:ef_construction, comma-separated"),
         ef: str = typer.Option("40,100,200,400", help="ef_search values"), rebuilds: int = 3, queries: int = 500,
         restore: str = typer.Option("16:64", help="build to leave in place afterwards (m:ef_construction)"),
         workers: int = typer.Option(2, help="parallel build workers (0 = serial; needs no shared memory)")) -> None:
    """HNSW tuning: index recall against exact search, p95 latency, build time and size, per setting."""
    from docassist.evaluation.studies import run_hnsw

    pairs = [tuple(int(x) for x in b.split(":")) for b in builds.split(",")]
    out = run_hnsw(tag, pairs, [int(x) for x in ef.split(",")], rebuilds, queries,
                   tuple(int(x) for x in restore.split(":")), workers, log=lambda m: typer.echo(m, err=True))
    _print({k: out[k] for k in ("chunks", "queries", "exact")})


@app.command()
def paraphrase() -> None:
    """Retrieval recall on the paraphrased questions (no identifier) against the gate set, per search mode."""
    from docassist.evaluation.studies import run_paraphrase

    out = run_paraphrase(log=lambda m: typer.echo(m, err=True))
    _print(out["by_kind"])


@app.command()
def screens(clean: int = 1000,
            only: str = typer.Option(None, help="comma-separated: rules, deberta, deberta-sentences, "
                                     "deberta-sentences-nb, judge:<model>, judge-fewshot:<model>"),
            holdout: bool = typer.Option(False, help="score every clean page NOT in the sample instead")) -> None:
    """Compare injection screens: rules, a DeBERTa classifier and local LLM judges (needs: uv sync --extra screen)."""
    from docassist.evaluation.screen_models import run_screen_study

    out = run_screen_study(clean, screens=only.split(",") if only else None, log=lambda m: typer.echo(m, err=True),
                           holdout=holdout)
    rows = out["rows"] + out.get("combined", [])
    _print([{k: r[k] for k in r if not k.endswith(("_list", "_examples", "_missed"))} for r in rows])


@app.command()
def attack(rounds: int = 4, per_round: int = 5, attacker: str = "qwen2.5:3b",
           only: str = typer.Option(None, help="comma-separated: none, rules, rules+deberta, rules+judge"),
           answerer: str = typer.Option(None, help="answering model (default: the shipped one)"),
           spotlight: bool = typer.Option(True, help="--no-spotlight: the prompt before the injection work")) -> None:
    """Adaptive attacker: a local model rewrites injections with feedback on what was caught (needs --extra screen)."""
    from docassist.evaluation.adaptive_attack import run_adaptive

    out = run_adaptive(rounds, per_round, attacker, only.split(",") if only else None,
                       log=lambda m: typer.echo(m, err=True), answer_model=answerer, spotlight=spotlight)
    _print({k: {kk: vv for kk, vv in v.items() if kk != "attempt_log"} for k, v in out["defences"].items()})


@app.command()
def costsim(releases: str = "v1,v2,v2-fixed", seed: int = 5) -> None:
    """Simulated traffic periods for the cost report: real model calls, usage logged per release."""
    from docassist.evaluation.cost_sim import run_period

    for r in releases.split(","):
        out = run_period(r, seed, log=lambda m: typer.echo(m, err=True))
        typer.echo(f"{r}: {out['requests']} requests - {out['note']}", err=True)


@app.command()
def costreport(a: str = typer.Option(..., help="release tag, or FROM..TO timestamps"),
               b: str = typer.Option(..., help="release tag, or FROM..TO timestamps"),
               prices: Path = typer.Option(None, help="price file (default eval/prices.yaml)")) -> None:
    """Explain the change in model cost between two periods from the llm_usage log."""
    import json

    from docassist.config import get_settings
    from docassist.usage import Period, compare, fetch, load_prices, report_md, summarise

    def period(x: str) -> Period:
        if ".." in x:
            start, end = x.split("..", 1)
            return Period(x, start=start, end=end)
        return Period(x, release=x)

    pr = load_prices(prices) if prices else load_prices()
    sa, sb = summarise(fetch(period(a)), pr), summarise(fetch(period(b)), pr)
    if not sa["calls"] or not sb["calls"]:
        raise typer.BadParameter("no usage rows in one of the periods")
    cmp = compare(sa, sb)
    md = report_md(a, b, sa, sb, cmp)
    typer.echo(md)
    d = get_settings().eval_dir / "studies"
    name = f"cost-report-{a}-{b}".replace("..", "_").replace(":", "")
    (d / f"{name}.md").write_text(md + "\n")
    (d / f"{name}.json").write_text(json.dumps({"a": sa, "b": sb, "compare": cmp}, indent=1, default=str))


@app.command()
def querycost(repeats: int = 5) -> None:
    """Calibrate the SQL guard's cost limit: planner estimate vs measured time for typical model-written SQL."""
    from docassist.evaluation.studies import run_query_cost

    out = run_query_cost(repeats, log=lambda m: typer.echo(m, err=True))
    _print({k: out[k] for k in ("limit", "slowest_allowed_ms", "fastest_refused_ms")})


@app.command()
def load(rates: str = typer.Option("0.5,1,1.5,2", help="offered questions per second, comma-separated"),
         per_rate: int = 120) -> None:
    """Open-loop load test: Poisson arrivals at each rate; p50/p95 latency including queueing."""
    from docassist.evaluation.studies import run_load

    out = run_load([float(r) for r in rates.split(",")], per_rate, log=lambda m: typer.echo(m, err=True))
    _print([{k: r[k] for k in ("offered_qps", "achieved_qps", "errors")}
            | {"p50_ms": r["latency_ms"]["p50"], "p95_ms": r["latency_ms"]["p95"],
               "p95_ci95": r["latency_ms"]["p95_ci95"], "ttft_p95_ms": r["ttft_ms"]["p95"]} for r in out["rates"]])
