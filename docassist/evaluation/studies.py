"""Measurement studies behind the follow-up answers in docs/review/:

  * sweep      - retrieval and answer quality across chunk sizes (each config gets its own index database)

Each study writes a JSON file to eval/studies/.
"""

from __future__ import annotations

import json
import os
import re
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
