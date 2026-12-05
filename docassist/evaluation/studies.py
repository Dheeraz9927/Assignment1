"""Measurement studies behind the follow-up answers in docs/review/:

  * sweep      - retrieval and answer quality across chunk sizes (each config gets its own index database)
  * stability  - the same build evaluated N times with caches off: how much do the scores move?

Each study writes a JSON file to eval/studies/.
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
