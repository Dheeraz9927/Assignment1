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
