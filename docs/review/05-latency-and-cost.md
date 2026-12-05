# 5. Latency (p95) and cost for 1,000 questions

> What are the p95 latency and the cost for 1,000 questions on your setup, and which step takes the most time?

## Short answer

- **p95 = 808 ms end to end for one user at a time** (95% interval 784–827 ms; p50 608 ms, p99 879 ms), over
  1,000 questions with every cache off. The setup is a laptop: Apple M4 Pro, Ollama on its GPU, and Postgres 16 +
  pgvector in Docker.
- **Under load,** with questions arriving at random times as real users would send them:

  | Load | p95 |
  |---|---|
  | 1 question per second | 1.36 s |
  | 1.5 questions per second | 1.42 s |
  | 2 questions per second | **4.2 s**: the setup saturates at about 1.8 questions per second |

  Past that point the queue grows without limit.
- **The LLM step takes 90% of the time:** about 340 ms reading the prompt (prefill) and 185 ms writing the
  answer. Search takes 10%, and the largest part of that is the **keyword (full-text) query**, not the vector
  query.
- **Time to first token is 551 ms at p95.** If answers were streamed, this is when the user would see the first
  word.
- **Cost:**
  - Locally, the marginal cost of 1,000 questions is electricity, **well under one cent**.
  - The same token volume on a hosted model would cost **about $0.13 per 1,000 questions** at small-model prices,
    or **about $2.60** at mid-tier prices.

  The questions used **733 input and 25 output tokens on average**, so input tokens drive the cost.
- **Fixed while measuring:** the per-question permission lookup opened a new database connection every time
  (15.6 ms). It now uses the pool and takes 2.1 ms.

## How it was measured

Two commands, following published LLM-serving benchmark practice (NVIDIA's RAG benchmarking guide and an IETF
draft on LLM benchmarking): service time one request at a time, then an **open-loop** load test with random
(Poisson) arrivals at increasing rates.

| | `docassist bench --n 1000` | `docassist load --rates 0.5,1,1.5,2,3 --per-rate 120` |
|---|---|---|
| What it measures | Service time and where it goes, stage by stage | Latency under concurrent load, including queueing |
| Arrivals | One question at a time | Random (Poisson) arrival times at a fixed average rate, independent of how fast answers come back |
| Questions | 1,000 | 120 per rate, 600 in total |
| Results | [eval/studies/bench.json](../../eval/studies/bench.json) | [eval/studies/load.json](../../eval/studies/load.json) |

Both use the same setup:
- **Questions:** generated from the synthetic corpus with the eval set's mix: 69% factual, 10% multi-document, 10%
  asked by users without access, 10% about documents that don't exist.
- **Caches off:** the LLM response cache and the query-embedding cache are off, so every question pays for its
  embedding and its generation. Document embeddings are already in the index, as in production.
- **Warm-up:** 5 questions first, to load the models.
- **Configuration:** `qwen2.5:1.5b` for answers, `nomic-embed-text` for embeddings, 120/25-word chunks, hybrid
  retrieval, top 5.
- **Instrumentation:** every stage is timed in the request path (`debug.timings_ms`), and Ollama's own counters
  give prefill and decode times and token counts.
- **Error bars:** every p95 comes with a 95% bootstrap interval, because a percentile measured on a sample is
  itself uncertain.

Code: `run_bench` and `run_load` in [studies.py](../../docassist/evaluation/studies.py).

## Results: one question at a time

| Stage | mean | p50 | p95 (95% interval) | p99 | share of total time |
|---|---|---|---|---|---|
| **End to end** | **606 ms** | **608 ms** | **808 ms** (784–827) | **879 ms** | 100% |
| Time to first token | 421 | 424 | 551 (544–558) | 588 | |
| LLM generation | 546 | 550 | 720 (712–744) | 804 | **90%** |
| … prefill (reading ~733 prompt tokens) | 342 | 351 | 463 | 492 | ~56% |
| … decode (writing ~25 tokens) | 185 | 172 | 308 | 389 | ~31% |
| Search (all of retrieval) | 59 | 55 | 103 (98–106) | 125 | 10% |
| … keyword (full-text) SQL | 37.4 | 34.2 | 75.8 | 92.8 | 6.2% |
| … embed the question | 10.9 | 10.2 | 14.4 | 32.5 | 1.8% |
| … vector SQL (HNSW + ACL filter) | 6.9 | 6.0 | 13.3 | 17.7 | 1.1% |
| … resolve the user's principals | 2.1 | 1.9 | 3.6 | 4.8 | 0.3% |
| … pooled connection checkout | 1.7 | 1.6 | 2.5 | 3.6 | 0.3% |
| … rank fusion | 0.5 | 0.5 | 0.6 | 1.2 | 0.1% |

- **Throughput:** 1,000 questions in 606 s, or **1.65 questions per second** from one model instance.
- **Slowest single question:** 1.18 s.
- **Time to first token** is measured as everything before the model starts writing: search, prefill and model
  overhead. The API currently returns whole answers, so this is the figure streaming would deliver.

**By question type (p95):**

| Type | p95 |
|---|---|
| Multi-document | 897 ms |
| Unanswerable | 829 ms |
| Factual | 764 ms |
| Permission-denied | 590 ms |

Permission-denied questions are the fastest because the refusal is short (15 output tokens on average, against 24
for factual and 39 for multi-document answers).

The benchmark does not score answers, but refusals line up exactly with the question types: **all 206**
permission-denied and unanswerable questions were refused, and **none of the 794** answerable questions were.

## Results: under load

| Offered load (questions/s) | Achieved (questions/s) | p50 | **p95** (95% interval) | Time to first token, p95 | Errors |
|---|---|---|---|---|---|
| 0.5 | 0.53 | 576 ms | **1.09 s** (0.91–1.27) | 0.89 s | 0 |
| 1.0 | 1.04 | 666 ms | **1.36 s** (1.07–1.66) | 1.23 s | 0 |
| 1.5 | 1.51 | 698 ms | **1.42 s** (1.27–1.59) | 1.27 s | 0 |
| 2.0 | 1.78 | 1.36 s | **4.17 s** (3.40–4.49) | 4.07 s | 0 |
| 3.0 | 1.90 | 12.8 s | **21.6 s** (21.2–21.9) | 21.5 s | 0 |

- **Up to 1.5 questions per second,** the service keeps up, and p95 stays at about 1.1–1.4 s. Even at low
  average load, p95 is above the one-at-a-time 0.81 s, because random arrivals sometimes bunch together and two
  questions share the GPU.
- **The capacity limit is about 1.8–1.9 questions per second.** Above it, questions arrive faster than they are
  answered and the queue grows for as long as the load lasts. At 3 per second, p95 reached 22 s after 41 s of
  load. No request failed; they waited.
- **The bottleneck under load is the same as without it:** the single LLM instance. Search is about 60 ms of a
  question's time and was never the constraint.

**What this means for sizing:** one instance of this setup serves about **1.5 questions per second with p95
under 1.5 s**. That is roughly 5,000 questions an hour, or 90,000 in a 16-hour day if load were perfectly even.
Real traffic peaks, so production capacity should be set from the peak rate:
- one GPU model server with continuous batching (vLLM or TGI) serves many concurrent requests at once, where
  Ollama here effectively serves one or two;
- add replicas behind a queue, sized with this same load test against the production hardware.

## Which step takes the most time, and what I would do about it

1. **LLM prefill, about 56% of the time.** Latency and cost scale with prompt length, and the prompt is mostly the
   five retrieved chunks.
   - Keep chunks small. We use 120 words; 500-word chunks would make prefill 3× longer.
   - Consider top-k 4 instead of 5 when the fourth and fifth results score far below the first.
   - Cache the fixed system prompt (prefix caching, supported by vLLM and similar servers).
   - Stream the answer, so the user sees the first word at time to first token, about 0.55 s at p95, instead of
     waiting about 0.8 s for the whole answer.
2. **LLM decode, about 31%.** Answers are already short (25 tokens on average, limited to 200). Under concurrent
   load, a batching server is the main lever (above).
3. **Keyword SQL, 6% (37 ms mean, 76 ms p95), about 5× slower than the vector query.** The cause is a known
   property of Postgres full-text search: `ts_rank` has to score *every* matching row, because there is no
   index-side top-k.
   - On the 52k-chunk long corpus, search p50 rose to 249 ms, of which **167 ms was this query** (vector SQL 33
     ms). It grows with the corpus and is the **first search component to fix at 10×**.
   - Fixes: cap the candidate set before ranking, or move to a BM25 index that ranks inside the index (ParadeDB's
     `pg_search`, or Tiger Data's `pg_textsearch`), which also adds the IDF weighting that `ts_rank` lacks.
4. **Fixed while measuring:**
   - **The principals lookup** opened a new owner connection per question (15.6 ms mean). It now runs on the
     pooled read-only role (`app_reader`, which can read the principals table): **2.1 ms**. It is still looked up
     on every request, so a group change applies to the very next question.
   - **The "hidden by permissions" count** in the UI used to run an extra unfiltered vector query on every search.
     It now runs only when the UI asks for it (`explain=True`).

## The effect of chunk size on latency and tokens

Measured with 50 questions per configuration on the long-document corpus (868 words per document on average, same
facts), with everything else equal:

| Chunk (words) | Prompt tokens per question | Prefill | p50 end to end |
|---|---|---|---|
| **120/25** | **885** | **435 ms** | **0.92 s** |
| 300/50 | 1,702 | 899 ms | 1.34 s |
| 500/100 | 2,529 | 1,394 ms | 1.91 s |

Bigger chunks cost about 3× the input tokens and 2× the latency, and they also retrieve worse (answer 2).

*An earlier version of this table had a p95 column, which showed 120/25 slightly slower than 300/50 at p95. With
50 questions, p95 rests on the 3 slowest answers, which is too few to compare. On the 1,000-question benchmark
above, the 95% interval of p95 is 784–827 ms. Random 50-question subsets of the same data give intervals about
160 ms wide, and up to 470 ms, far more than the 60 ms gap between those two p95 values. So only p50 is compared
here.*

## Cost for 1,000 questions

**Measured volumes:**
- **732,674 prompt tokens** and **24,508 completion tokens**, in 1,000 LLM calls;
- about 20,000 tokens for query embeddings (estimated: one short question each);
- 606 s of model time.

| Setup | Formula | Cost per 1,000 questions |
|---|---|---|
| **This laptop (actual)** | 606 s × ~60 W (assumed system draw under load; not metered) ≈ 0.01 kWh × €0.30/kWh | **≈ €0.003**. The hardware is already owned. |
| Hosted small model (illustrative $0.15 / $0.60 per 1M input / output tokens) | 0.733M × 0.15 + 0.0245M × 0.60 | **≈ $0.13** |
| Hosted mid-tier model (illustrative $3 / $15 per 1M) | 0.733M × 3 + 0.0245M × 15 | **≈ $2.57** |
| Hosted embeddings for the questions (illustrative $0.02 per 1M) | 0.02M × 0.02 | ≈ $0.0004 |
| Self-hosted GPU (assumed ~$0.70–1.00 per hour for an L4-class cloud GPU) | 606 s of service time | **≈ $0.12–0.17**. Lower per question with batching under real load |

- The per-token prices are **examples**, used to show the formula. With a chosen provider, replace them with that
  provider's current rates. The token counts are measured.
- **Input tokens are 97% of the volume,** so prompt length (chunk size × top-k) is what moves the bill. Output is
  already small.
- **Fixed costs are not per question:** the Postgres/pgvector search tier, about $3–5k/month at the 4 TB scale in
  DESIGN.md, dominates the per-question LLM cost until volumes are very high.
- **Scaled up:** at 5,000 users × 20 questions a day (100k a day), that is ≈ $375/month on a small hosted model or
  ≈ $7.7k/month on a mid-tier one. This is why the model choice is part of the release gate's job: a cheaper model
  is acceptable only if it passes the same 64 questions.

## Caveats

- Laptop numbers say little about production hardware in absolute terms. What carries over is the method and the
  **proportions**: the LLM step dominates, prompt length is the lever, and capacity is set by the model server.
- The load test runs the client on the same machine as the service, so the client shares CPU with search.
  Production load tests should run the client from a separate machine, as NVIDIA's guide recommends.
- Time to first token is derived from the model's own timings, not observed through a streaming API. The API
  returns whole answers.

**Sources:**
- [NVIDIA: RAG benchmarking methodology](https://docs.nvidia.com/reference-architectures/enterprise-rag-retrieval-scaling-and-sizing-guide/rag-benchmarking-methodology)
- [IETF draft: LLM benchmarking methodology](https://datatracker.ietf.org/doc/html/draft-gaikwad-llm-benchmarking-methodology-00)
  and [terminology](https://datatracker.ietf.org/doc/html/draft-gaikwad-llm-benchmarking-terminology-01)
- [NVIDIA: Benchmarking LLM inference at scale with AIPerf](https://developer.nvidia.com/blog/benchmarking-llm-inference-at-scale-with-aiperf)
- [Neon: Postgres full-text search vs Elasticsearch](https://neon.com/blog/postgres-full-text-search-vs-elasticsearch)
- [ParadeDB: Implementing BM25 in PostgreSQL](https://www.paradedb.com/learn/search-in-postgresql/bm25)
- [Tiger Data: pg_textsearch, BM25 in Postgres](https://tigerdata.com/blog/pg-textsearch-bm25-full-text-search-postgres)
