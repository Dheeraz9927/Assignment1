#!/usr/bin/env bash
# Reproduces every number in docs/review/. Needs Postgres (docker compose up -d postgres) and Ollama with
# nomic-embed-text and qwen2.5:1.5b. Takes ~4 hours on an M-series laptop, mostly embedding the long corpus once per chunk setting.
set -euo pipefail
cd "$(dirname "$0")/../.."
ROOT=$(pwd)
BASE_URL=${DOCASSIST_DATABASE_URL:-postgresql://docassist:docassist@localhost:5432/docassist}
log() { echo "[$(date +%H:%M:%S)] $*"; }

log "1-2/12 chunk-size study on both corpora (see run_chunking.sh)"
"$ROOT/eval/studies/run_chunking.sh"

log "3/12 stability: same build, 5 runs, caches off, greedy decoding (temperature 0)"
uv run docassist stability --runs 5 --temperature 0

log "4/12 stability with sampling on (temperature 0.7) to show what decoding noise does to the gate"
uv run docassist stability --runs 5 --temperature 0.7

log "5/12 latency and tokens over 1,000 questions, one at a time"
uv run docassist bench --n 1000

log "6/12 open-loop load test: Poisson arrivals at 0.5-3 questions per second"
uv run docassist load --rates 0.5,1,1.5,2,3 --per-rate 120
log "7/12 prompt injection: poisoned-document cases under four defence setups, 3 runs each"
uv run docassist injection --runs 3
log "8/12 SQL cost check: planner estimate against measured time for 12 query shapes"
uv run docassist querycost --repeats 5
log "9/12 HNSW tuning on both corpora against exact search (rebuilds the index; restores the shipped build)"
uv run docassist hnsw --tag short --rebuilds 3 --restore 48:400
DOCASSIST_DATABASE_URL="${BASE_URL%/*}/docassist_long" uv run docassist hnsw --tag long --rebuilds 2 \
  --ef 40,100,200,400,800 --workers 0 --restore 48:400
log "10/12 paraphrased questions (no identifier): retrieval per search mode, then full answers"
uv run docassist paraphrase
uv run docassist eval --questions eval/paraphrase.jsonl --label paraphrase
log "11/12 model-based injection screens: rules, DeBERTa classifier, qwen judges (needs: uv sync --extra screen)"
uv run docassist screens --clean 1000
uv run docassist screens --holdout --only rules,deberta,deberta-sentences-nb,judge-fewshot:qwen2.5:3b
log "12/12 adaptive attacker against the screens: shipped answerer, spotlighting off, 3B answerer"
uv run docassist attack
uv run docassist attack --no-spotlight
uv run docassist attack --answerer qwen2.5:3b
log "done"
