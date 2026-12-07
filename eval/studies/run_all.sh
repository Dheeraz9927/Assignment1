#!/usr/bin/env bash
# Reproduces every number in docs/review/. Needs Postgres (docker compose up -d postgres) and Ollama with
# nomic-embed-text and qwen2.5:1.5b. Takes ~4 hours on an M-series laptop, mostly embedding the long corpus once per chunk setting.
set -euo pipefail
cd "$(dirname "$0")/../.."
ROOT=$(pwd)
BASE_URL=${DOCASSIST_DATABASE_URL:-postgresql://docassist:docassist@localhost:5432/docassist}
log() { echo "[$(date +%H:%M:%S)] $*"; }

log "1-2/7 chunk-size study on both corpora (see run_chunking.sh)"
"$ROOT/eval/studies/run_chunking.sh"

log "3/7 stability: same build, 5 runs, caches off, greedy decoding (temperature 0)"
uv run docassist stability --runs 5 --temperature 0

log "4/7 stability with sampling on (temperature 0.7) to show what decoding noise does to the gate"
uv run docassist stability --runs 5 --temperature 0.7

log "5/7 latency and tokens over 1,000 questions, one at a time"
uv run docassist bench --n 1000

log "6/7 open-loop load test: Poisson arrivals at 0.5-3 questions per second"
uv run docassist load --rates 0.5,1,1.5,2,3 --per-rate 120
log "7/7 prompt injection: poisoned-document cases under four defence setups, 3 runs each"
uv run docassist injection --runs 3
log "done"
