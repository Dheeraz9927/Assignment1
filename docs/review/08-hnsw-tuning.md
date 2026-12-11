# 8. Tuning the vector index, and a standing check in CI

> Your check with exact search found a vector recall of 0.46 through the HNSW index against 0.67 with exact search on
> long documents. Please tune the index, for example m, ef_construction and ef_search, and report recall, p95
> latency, build time and index size for at least three settings, with exact search as the reference. Please also
> add the standing check you proposed to CI and show one run where it fails.

## Short answer

- **Four build settings and five search settings were tested on both corpora**, with exact search as the reference.
  Each build was repeated (3 times on the short corpus, 2 on the long one), because HNSW builds are randomised and
  the spread between builds turned out to matter.
- **The build mattered far more than the search list.** On the long corpus (52,194 chunks):

  | | index recall | doc recall@5 | p95 | build |
  |---|---|---|---|---|
  | exact search (reference) | 1.000 | 0.667 | 510 ms | none |
  | as shipped before: m=16, ef_construction=64, ef_search=100 | 0.69 | 0.40 | 33 ms | 19 s |
  | m=48, ef_construction=400, ef_search=800 | **0.96** | **0.65** | 58 ms | 132 s |

  The vector-only recall gap closes from 11 questions to 1, at about a ninth of the time of exact search.
- **Shipped now:** `m=48, ef_construction=400` (a migration rebuilds an index built with other settings) and
  `ef_search=400`. On the production corpus the index now returns 99.5% of the exact top-40 for the gate
  questions, at a p95 of about 8 ms.
- **Two findings I did not expect:**
  1. **The permission filter needs pgvector's iterative scan.** With it switched off, the index returns only
     38–49% of the exact result, because the filter throws away most of what the index found. The scan is fast
     (7 ms) and silently wrong.
  2. **An average can hide a question the index loses completely.** On a database built the way CI builds it
     (documents inserted one by one), the index scored 0.98 overall but returned *nothing* of the right result for
     one question: the graph search never reached that cluster of near-identical account plans.
- **The standing check is now part of the release gate:**
  - `index_recall` has a floor of **0.98**: the share of the exact top-40 chunks the index returns, for every gate
    question, as that question's user;
  - `index_misses` has a ceiling of **0**: the number of questions where the index returns less than half.
- **The failing run:** a demo branch turns iterative scan off, a plausible latency "optimisation". The tests
  still pass, and **the gate fails on both index checks**. Links are below.

## 1. What was measured

`uv run docassist hnsw` ([studies.py](../../docassist/evaluation/studies.py),
[index_check.py](../../docassist/retrieval/index_check.py)). For each build setting:

- **Build time and index size.** Builds use `maintenance_work_mem = 1GB`, so the graph fits in memory.
  - The short corpus is built with 2 parallel workers.
  - The long corpus is built serially, because a parallel build keeps the graph in shared memory and Docker's
    default `/dev/shm` (64 MB) cannot hold it. On the long corpus the first attempt failed with "No space left on
    device".
- **Index recall@40:** of the 40 chunks exact search returns, how many the index returns. It is measured over 500
  queries (the eval questions plus generated ones), each as its user:
  - with the permission filter and RLS, as production searches;
  - without the filter, to separate graph quality from the effect of filtering.
- **p50 and p95 latency** of the vector query, after a warm-up.
- **Doc recall@5:** the eval's vector-only retrieval score on the 48 answerable gate questions. This is the
  0.46 / 0.67 number from answer 2.

The exact result for each query is computed once, as the same SQL with index scans switched off.

One measurement trap is worth recording. Without a filter, Postgres plans the query on the small corpus as a
sequential scan plus sort, which *is* exact search. My first "unfiltered" numbers were therefore a perfect 1.0
without touching the index. The diagnostic now forces the index.

## 2. Long-document corpus (52,194 chunks)

Mean over 2 builds, with (min–max). Exact search: p95 510 ms, doc recall@5 0.667. All rows use iterative scan
`relaxed_order` unless marked.

| m | ef_construction | build | ef_search | index recall@40 | unfiltered | queries < 0.5 | p95 | doc recall@5 |
|---|---|---|---|---|---|---|---|---|
| 16 | 64 | 19 s | 100 | 0.692 (0.673–0.710) | 0.773 | 136 | 33 ms | 0.396 |
| 16 | 64 | 19 s | 100, **iterative scan off** | 0.379 | 0.773 | 305 | 7 ms | 0.396 |
| 16 | 64 | 19 s | 800 | 0.797 | 0.856 | 73 | 37 ms | 0.427 |
| 16 | 200 | 38 s | 100 | 0.810 (0.785–0.836) | 0.880 | 57 | 35 ms | 0.531 |
| 16 | 200 | 38 s | 800 | 0.897 | 0.953 | 23 | 42 ms | 0.562 |
| 32 | 200 | 60 s | 100 | 0.800 | 0.834 | 73 | 45 ms | 0.490 |
| 32 | 200 | 60 s | 800 | 0.899 | 0.938 | 27 | 46 ms | 0.562 |
| 48 | 400 | 132 s | 100 | 0.882 (0.864–0.900) | 0.907 | 27 | 55 ms | 0.562 |
| 48 | 400 | 132 s | 400 | 0.923 | 0.962 | 15 | 58 ms | 0.594 |
| **48** | **400** | 132 s | **800** | **0.959** (0.954–0.963) | 0.984 | 5 | 58 ms | **0.646** |

Full table, including every ef_search value: [eval/studies/hnsw-long.md](../../eval/studies/hnsw-long.md).

## 3. Production corpus (5,724 chunks)

Mean over 3 builds. Exact search: p95 34 ms, doc recall@5 0.8125.

| m | ef_construction | build | ef_search | index recall@40 | unfiltered | queries < 0.5 | p95 | doc recall@5 |
|---|---|---|---|---|---|---|---|---|
| 16 | 64 | 1.1 s | 100 | 0.896 (0.870–0.912) | 0.931 | 21 | 6.3 ms | 0.694 (0.604–0.750) |
| 16 | 64 | 1.1 s | 100, iterative scan off | 0.484 | 0.931 | 257 | 6.2 ms | 0.694 |
| 16 | 200 | 2.1 s | 100 | 0.962 | 0.993 | 2 | 6.2 ms | 0.799 |
| 32 | 200 | 3.7 s | 200 | 0.977 | 0.999 | 1 | 6.7 ms | 0.806 |
| 48 | 400 | 7.0 s | 200 | 0.993 | 0.999 | 0 | 7.4 ms | 0.806 |
| **48** | **400** | 7.0 s | **400** | **0.996** | 1.000 | 0 | 8.2 ms | **0.812** |

Full table: [eval/studies/hnsw-short.md](../../eval/studies/hnsw-short.md).

## 4. What the numbers say

- **`ef_construction` is the most effective setting.** Going from 64 to 200 at m=16 lifts long-corpus index recall
  from 0.69 to 0.81 and doc recall from 0.40 to 0.53, at no cost per query. m=32 alone adds nothing over that;
  m=48 together with ef_construction=400 is the best of the four builds.
- **`ef_search` helps, but cannot repair a weak build.** The default build at ef_search 800 (0.80) is still below
  the better build at 100 (0.88).
- **Index size does not change with m.** It is 204 MB on the long corpus for every setting. Each 768-dimension
  vector takes 3 KB, and the neighbour lists are small next to it. Build time grows about 7×.
- **The permission filter needs iterative scan.** Without it, the index hands over its ef_search candidates once,
  RLS removes those the user cannot see, and fewer than 40 remain. With it, pgvector keeps searching.
- **Builds vary.** On the production corpus the default build's doc recall ranged from 0.60 to 0.75 across 3
  rebuilds of the same data.
  - Answer 2 measured a single long-corpus build at 0.458. The two new builds of the same setting gave 0.375 and
    0.417. That build also used the database's default 64 MB of build memory, not 1 GB.
  - So one-off index comparisons mislead. With m=48 and ef_construction=400, rebuilds of the production corpus
    gave the same result every time.
- **Why recall is so low on this corpus.** The long synthetic corpus pads every document with near-identical
  generic sections, and the short one has hundreds of near-identical templates. Approximate search finds tight
  clusters of near-duplicates hard to navigate. Real documents are usually more varied, so these figures are
  pessimistic, but the method carries over.

**Production choice:**
- **Build:** m=48, ef_construction=400 in [schema.sql](../../docassist/db/schema.sql). An index with other settings
  is dropped and rebuilt by `docassist init`.
- **Search:** ef_search=400 in [config.py](../../docassist/config.py), keeping iterative scan.
- **At 4 TB scale:** ef_construction is a one-off build cost, ef_search is paid on every query, so I would measure
  ef_search again on the real data with this same study.

## 5. A database built the way CI builds it

My study rebuilt the index in one go on a full table. CI, and any new deployment, creates the index on an empty
table and the indexer then inserts documents one by one, in path order, so all the account plans arrive together.
I reproduced that in a fresh database:

| index built by | ef_search | index recall | questions under half |
|---|---|---|---|
| inserting rows one by one | 200 | 0.983 | **1** (q031 got 0 of 40) |
| inserting rows one by one | 400 | 0.997 | 0 |
| one bulk rebuild | 200 | 0.998 | 0 |

- **What went wrong with q031** ("Who is the account owner in account plan ACCT-5149?"): the search stayed among
  700 near-identical incident reports and never reached the 500 near-identical account plans. Raising
  `max_scan_tuples` and switching to strict ordering did not help; a larger search list did.
- **This is why `ef_search` is 400, not 200,** and why the gate counts lost questions as well as the average.
- **pgvector's own advice is to build the index after loading the data.** For a first load at scale, I would create
  the index after the bulk load rather than before it.

## 6. The standing check in the release gate

In [runner.py](../../docassist/evaluation/runner.py), after the eval questions are answered:

```yaml
floors:
  index_recall: 0.98        # share of the exact top-40 chunks the HNSW index returns
ceilings:
  index_misses: 0           # questions where the index returns under half of the exact top-40
```

- **Index recall** is measured exactly as production searches: as each question's user, with RLS and the
  permission filter, and with the configured ef_search and iterative scan. Exact search is the same query in the
  same transaction with index scans off.
- **The check costs about 2 s** for 74 questions.
- **The job summary prints it**, with the lowest-scoring questions:

  ```
  Vector index: the HNSW index returned 99.5% of the exact top-40 chunks over 74 questions (ef_search 400,
  iterative scan relaxed_order); 0 question(s) under half; lowest: q058 0.80, q050 0.95, q054 0.95.
  ```

**Why a separate check, when the gate already measures recall?** Hybrid search hides a weak index. In answer 2,
recall@5 stayed at 1.00 at every chunk size because keyword search finds the identifier. The paraphrased questions
in [answer 9](09-paraphrased-questions.md) show the same: with the old index, vector-only recall on them was 0.425
against 0.525 exact, while hybrid recall moved only from 0.85 to 0.825.

**Why these limits:**

| setting | index recall on the 74 gate questions | questions under half |
|---|---|---|
| shipped (48/400, ef_search 400), 5 rebuilds | 0.995 every time | 0 |
| shipped build, ef_search 200, 5 rebuilds | 0.981–0.995 | (not counted) |
| old default (16/64, ef_search 100), 5 rebuilds | 0.843–0.926 | 2 |
| old default build, ef_search 400 | 0.971 | 0 |
| shipped build, ef_search 10, iterative scan off | 0.194 | many |

- The floor of 0.98 leaves the shipped index 1.5 points of margin.
- It fails reverting to the old build, even with a large search list.
- The misses ceiling catches a lost cluster that the average hides.

Tests: [tests/test_index_check.py](../../tests/test_index_check.py) (the shipped index passes; iterative scan off
fails both checks).

## 7. The failing run

Branch [`demo/index-check-failure`](https://github.com/Dheeraz9927/Assignment1/tree/demo/index-check-failure) changes
one thing: it sets `DOCASSIST_HNSW_ITERATIVE_SCAN=off` on the gate step. That is a plausible latency "optimisation":
on the long corpus it cuts p95 from 33 ms to 7 ms.

[CI run 48716396953](https://github.com/Dheeraz9927/Assignment1/actions/runs/48716396953):

- **lint + tests: passed.**
- **evaluation release gate: failed.**

```
RELEASE GATE FAILED: index_recall (floor), index_misses (ceiling)
| index_recall | floor   | 0.9588 | 0.98 | FAIL |
| index_misses | ceiling | 3      | 0    | FAIL |
74/74 questions passed.
Vector index: the HNSW index returned 95.9% of the exact top-40 chunks over 74 questions (ef_search 400,
iterative scan off); 3 question(s) under half; lowest: q060 0.00, q061 0.00, q065 0.05.
```

**All 74 questions still passed.**
- Hybrid search covered for the index, which is exactly why the index needs its own check.
- Three questions got nothing, or almost nothing, from the index. Without iterative scan, the index hands over its
  400 nearest chunks once, and RLS then removes those the user cannot open.
- For q060 and q061 (questions about things outside the user's access) and q065, none of the 400 nearest chunks
  were visible to the asking user. Those users can open 34–51% of the corpus. With iterative scan, pgvector keeps
  searching until it has 40 visible chunks.

## 8. Limits

- **The two corpora are synthetic and full of near-duplicates**, which is hard for any approximate index. The
  absolute numbers are pessimistic; the method (rebuild several times, compare with exact search under the real
  permission filter) is what carries over.
- **Index recall is relative to exact search, not to the right answer.** Exact vector search itself finds the right
  document for only 67% (long) and 81% (short) of the questions. Hybrid search is what makes the system reliable.
- **Latency was measured on a laptop**, one query at a time, with the index in memory. At 4 TB the index will not
  fit in memory, and p95 will be dominated by disk reads. There I would look at `halfvec` (half the size) and
  partitioning before raising ef_search further.

Reproduce: `uv run docassist hnsw --tag short` on the main database, and with `DOCASSIST_DATABASE_URL` pointing at
the long-corpus database, `uv run docassist hnsw --tag long --rebuilds 2 --ef 40,100,200,400,800 --workers 0`.
