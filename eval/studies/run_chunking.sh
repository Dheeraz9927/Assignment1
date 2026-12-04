#!/usr/bin/env bash
# Reproduces the chunk-size study in docs/review/02-chunk-size.md. Needs Postgres (docker compose up -d postgres)
# and Ollama with nomic-embed-text and qwen2.5:1.5b. Takes ~3 hours on an M-series laptop, mostly embedding the
# long corpus once per setting (7 settings).
set -euo pipefail
cd "$(dirname "$0")/../.."
ROOT=$(pwd)
BASE_URL=${DOCASSIST_DATABASE_URL:-postgresql://docassist:docassist@localhost:5432/docassist}
SIZES="60:10,120:25,300:50,500:100"
VARIANTS="120:0,120:25:sentences,120:0:sentences"   # no overlap; sentence-aware splitting
log() { echo "[$(date +%H:%M:%S)] $*"; }

log "1/4 standard corpus (avg 82 words per document): full system and vector-only, through the HNSW index"
uv run docassist generate >/dev/null && git diff --exit-code eval/questions.jsonl
uv run docassist index >/dev/null
uv run docassist sweep --configs "$SIZES" --tag short
uv run docassist sweep --configs "$VARIANTS" --tag short-extra

log "2/4 long-document corpus (same facts and questions, avg 868 words per document)"
uv run docassist generate --long-docs --data-dir "$ROOT/data_long" --eval-dir "$ROOT/data_long/eval" >/dev/null
diff -q eval/questions.jsonl data_long/eval/questions.jsonl
LONG_URL=$(uv run python -c "from docassist.evaluation.experiments import ensure_database as e; print(e('$BASE_URL', 'docassist_long'))")
LONG=(env DOCASSIST_DATA_DIR="$ROOT/data_long" DOCASSIST_DATABASE_URL="$LONG_URL")
"${LONG[@]}" uv run docassist sweep --configs "$SIZES" --tag long
"${LONG[@]}" uv run docassist sweep --configs "$VARIANTS" --tag long-extra

log "3/4 vector-only with exact nearest-neighbour search (deterministic; isolates chunking from index-build noise)"
DOCASSIST_EXACT_SEARCH=true uv run docassist sweep --configs "$SIZES,$VARIANTS" --modes vector --tag short-exact
DOCASSIST_EXACT_SEARCH=true "${LONG[@]}" uv run docassist sweep --configs "$SIZES,$VARIANTS" --modes vector --tag long-exact

log "4/4 repeat one exact run, and try larger HNSW search lists, on the long corpus"
DOCASSIST_EXACT_SEARCH=true "${LONG[@]}" uv run docassist sweep --configs 120:25 --modes vector --tag long-exact-repeat
for ef in 100 400 1000; do
  DOCASSIST_HNSW_EF_SEARCH=$ef "${LONG[@]}" uv run docassist sweep --configs 120:25 --modes vector --tag long-ef$ef
done
log "done"
