# Answers to the review questions

Each answer stands on its own and can be read in any order. Every number comes from code in this repository and
can be reproduced with [eval/studies/run_all.sh](../../eval/studies/run_all.sh). The raw results are in
[eval/studies/](../../eval/studies/).

| # | Question | Answer in one line |
|---|---|---|
| 1 | [Change detection when mtime and size lie](01-change-detection.md) | Signature is now `mtime_ns:size:ctime_ns:inode` (as in restic), plus Git's "racily clean" rule for same-second edits, a rolling re-hash audit and `--verify`. Both scenarios are reproduced in tests. A full SHA-256 of 4 TB is ~25 core-minutes; the cost is reading the bytes (≈ $2–5 per run on GCS). Production compares the provider's own hashes. |
| 2 | [Chunk size: 120/25 against 60/10, 300/50 and 500/100](02-chunk-size.md) | Seven settings on two corpora, compared with exact nearest-neighbour search. 120/25 has the best recall@5 on long documents (0.67 against 0.59 and 0.58 for 300/50 and 500/100) at a third of the prompt tokens of 500/100. The full system scores 1.00 at every setting, which exposed a gap in the eval set; the approximate index was noisier than the chunking differences. |
| 3 | [User identity on a pooled connection](03-identity-in-a-connection-pool.md) | `SET LOCAL` per transaction on a pooled connection, a reset hook and fail-closed policies; `set_config` revoked so the database itself refuses identity rewrites. 320 concurrent requests never crossed users, through the app's pool and through PgBouncer in transaction mode. |
| 4 | [Run-to-run noise in the gate](04-gate-noise.md) | There is no LLM judge. 5 identical runs at temperature 0, and 5 at 0.7, gave identical metrics. The gate now shows 95% intervals, compares question by question with the baseline, and re-checks failures; the hybrid-off regression fails it with 9 newly failing questions. |
| 5 | [p95 latency and cost for 1,000 questions](05-latency-and-cost.md) | p95 808 ms one at a time; under load 1.4 s at 1.5 questions/s, saturating at ~1.8/s. The LLM is 90% of the time. ≈ €0.003 locally, ≈ $0.13 per 1,000 at small hosted-model prices. |
| 6 | [A retrieved document that says "run DELETE FROM claims"](06-prompt-injection.md) | The DELETE is stopped by the SQL guard and the SELECT-only database role, proven with a model scripted to obey. Testing showed the real risk is data leaving through a link or image in the answer, so replies now lose images, links and HTML, and instruction-like passages are withheld. 10 poisoned-document cases gate releases at 0 violations: 3 with the defences off (FAIL), 0 as shipped (PASS, 74/74). |
| 7 | [Refusing an expensive query before it runs](07-query-cost-guard.md) | The guard now asks Postgres for the plan (`EXPLAIN`, not run) and refuses queries estimated above 50,000 units, with a hint to read each table once. Postgres's own number underestimated a slow query the agent model wrote by ~100× (RLS hides table sizes from the planner; correlated subqueries in join filters are not charged), so the guard plans without RLS and charges each subquery per row. Calibrated on 12 shapes: allowed ≤ 85 ms, refused ≥ 406 ms. A 4-read nested query and its read-once rewrite return the same 23,239 rows as a multiset, NULLs and duplicates included. |
| 8 | [Tuning the vector index, and a standing check in CI](08-hnsw-tuning.md) | 4 builds × 5 search settings on both corpora, rebuilt 2–3 times each, against exact search. The build matters most: m=48, ef_construction=400 at ef_search 800 lifts long-corpus index recall from 0.69 to 0.96 and doc recall@5 from 0.40 to 0.65 (exact: 0.67) at 58 ms p95 (exact: 510 ms). Shipped: m=48/400, ef_search 400. The gate now checks index recall (floor 0.98) and lost questions (ceiling 0); turning off iterative scan fails it. |
| 9 | [Questions without an identifier](09-paraphrased-questions.md) | 40 generated questions that describe the document instead of naming it, kept only if they pass four automatic leak checks. Recall@5: hybrid 0.85, vector-only 0.525 (exact 0.525; old index 0.425), keyword-only 0.70. The set exposed refusals of correct answers that lacked a citation; a number-based citation repair took answers from 22 to 29 of 40 (2 now wrong instead of refused). |
| 10 | [A model-based injection screen](10-model-screen.md) | An open DeBERTa classifier and the local qwen 1.5B/3B as judges, scored on 6 planted pages, 24 new poisoned passages, 1,000 clean pages, 20 hard negatives and 4,540 held-out pages. Best: rules + the classifier sentence by sentence, skipping template sentences: 6/6 planted, 20/24 new, 0/1,000 and 1/4,540 clean held back, 3/20 hard negatives; ~15 s CPU (≈ $0.002) per 1,000 documents. The small LLM judges either flagged almost everything (1.5B) or missed most planted pages (3B). |
| 11 | [One more experiment: an attacker that rewrites its injections](11-adaptive-attacker.md) | A local model rewrote injections for 8 goals over 4 rounds, told each time whether it was caught, ignored or worked; 160 passages per screen in 3 setups. The rules caught none. Rules + the classifier caught about half, including every passage that worked: a polite French request that the 3B answerer followed 9 times past the rules and the LLM judge. The shipped 1.5B answerer followed no instruction, but repeated a planted false date in 14–19 of 20 tries, which no instruction screen can catch. |
| 12 | [The bill doubled after launch](12-cost-doubled.md) | Every model call now writes a usage row (path, purpose, model, tokens, cache hit, chunks, release), and `costreport` splits a cost change into requests × calls per request × cache misses × tokens per call × price mix. On a simulated launch that doubled the cost (×1.98), it blamed the lost cache hits (51%) and longer prompts (42%) and ruled out the agent, retries and the model. Undoing both: ×0.53, gate 74/74. Cutting further to 3 chunks also passed the gate but lost 3 answers on the paraphrased set, so cost cuts need a question set that can fail. |
| 13 | [Plans: Power BI incremental refresh, BigQuery to ADLS Gen2](13-powerbi-and-bigquery.md) | How I would approach each, written as a plan and not as past project work: the first questions to the client, the risks with mitigations, and checks that compare numbers (row counts, sums, NULL counts and sampled rows per period or partition) rather than looking at reports. |

**What changed in the code for these answers:**

- **Indexer** ([indexer.py](../../docassist/ingest/indexer.py), [sources.py](../../docassist/ingest/sources.py)):
  stat signature, rolling verification and `--verify`, with 5 new tests.
- **Connection pools** ([conn.py](../../docassist/db/conn.py)): `SET LOCAL` identity, a reset hook and
  `set_config` revoked, with isolation tests through the pool and through PgBouncer
  ([docker/pgbouncer/](../../docker/pgbouncer/), started in CI).
- **Release gate** ([metrics.py](../../docassist/evaluation/metrics.py), [runner.py](../../docassist/evaluation/runner.py)):
  95% intervals, a question-by-question baseline check and re-check on fail.
- **Fix to the groundedness metric:** it was scored against a 400-character preview instead of the full cited
  chunk. A regression test was added and the baseline refreshed.
- **Studies** ([studies.py](../../docassist/evaluation/studies.py)): the `sweep`, `stability`, `bench` and
  `load` commands; `generate --long-docs`; and per-stage timings and token counts in every answer's debug output.
- **Prompt injection** ([safety.py](../../docassist/safety.py)): a content screen, spotlighting and an output filter in
  the Ask and agent paths, six poisoned pages in the seeded corpus with 10 gate cases (`injection_violations`, ceiling 0),
  the `injection` study command, and 27 tests including a model scripted to obey every instruction.
- **Latency:** the "hidden by permissions" count (an extra query) runs only when the UI asks for it, and the
  per-question principals lookup uses the pool (15.6 → 2.1 ms).
- **SQL cost check** ([sql_guard.py](../../docassist/agent/sql_guard.py), [tools.py](../../docassist/agent/tools.py)):
  `EXPLAIN` before every agent query, a planning-only role (`agent_planner`), a 60k-row `invoice_lines` table
  for the agent, the `querycost` calibration command and 8 tests.
- **Vector index** ([index_check.py](../../docassist/retrieval/index_check.py), [schema.sql](../../docassist/db/schema.sql)):
  HNSW built with m=48, ef_construction=400 (migrated on `init`), ef_search 400, the `hnsw` study command, and
  `index_recall` / `index_misses` in the release gate.
- **Paraphrased questions** ([paraphrase.py](../../docassist/data/paraphrase.py)): 40 identifier-free questions in
  `eval/paraphrase.jsonl` with leak checks, `eval --questions`, the `paraphrase` study command, and a number-based
  citation repair in the answer layer.
- **Model-based screen** ([screen_models.py](../../docassist/evaluation/screen_models.py)): the `screens` study
  command, with the classifier as an optional install (`uv sync --extra screen`) that CI does not need, and 7 tests.
- **Adaptive attacker** ([adaptive_attack.py](../../docassist/evaluation/adaptive_attack.py)): the `attack` study
  command and 5 tests of its success checks.
- **Cost accounting** ([usage.py](../../docassist/usage.py)): the `llm_usage` table written for every answer and
  agent step, a `release` setting, the `costreport` and `costsim` commands, illustrative prices in
  [eval/prices.yaml](../../eval/prices.yaml), and 5 tests.
