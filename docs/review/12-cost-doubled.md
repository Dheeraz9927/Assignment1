# 12. The bill doubled after launch

> A client's monthly bill for a document assistant like yours doubled after launch. From your logs and your cost
> study, how would you find where the money went, for example longer prompts, more retrieved chunks, retries, the
> agent loop or a model change? Which three changes would you try first, and how would you prove that the release
> gate scores did not drop?

## Short answer

- **The logs had a gap, so I closed it first.** Token counts were only in each answer's debug output and in the
  benchmark study. Now every model call made for a request writes one row to `llm_usage`, with:
  - path (ask / agent) and purpose, and the step in the agent loop;
  - model, and prompt and completion tokens;
  - whether the cache answered it, and how many chunks were in the prompt;
  - the release that served it.

  The write is best effort: a failed write never fails the user's request.
- **`docassist costreport --a <period> --b <period>`** explains a change in cost as factors that multiply:

  > cost = requests × model calls per request × share of calls not served by the cache × tokens per call × model
  > price mix

  Each suspect in the question is one factor or breakdown:

  | Suspect | Where it shows |
  |---|---|
  | Longer prompts | tokens per paid call |
  | More retrieved chunks | chunks per answer prompt |
  | Retries | model calls per request (purpose `answer`, more than 1) |
  | Agent loop | agent calls per agent request, mean and maximum |
  | Model change | model price mix, cost by model |
- **A launch that doubled the cost, reproduced.**
  - I ran real traffic through the local models in three periods:
    - **v1**, as shipped;
    - **v2**, "after launch";
    - **v2-fixed**, with v2's traffic and the report's two findings undone.
  - v2 made two changes that each looked harmless, plus 10% more traffic:
    - 8 chunks per prompt instead of 5, "for better recall";
    - temperature 0.3 instead of 0, "for more natural answers". That quietly turned off the answer cache, which
      only stores repeatable (greedy) answers.
  - The report, without knowing any of this, gave:

  | Factor | v1 | v2 | × | Share of the change |
  |---|---|---|---|---|
  | Requests | 88 | 97 | ×1.10 | 14% |
  | Model calls per request | 1.09 | 1.09 | ×1.00 | 0% |
  | Share of calls not served by the cache | 0.71 | 1.00 | **×1.41** | **51%** |
  | Tokens per paid call | 806 | 1,128 | **×1.33** | **42%** |
  | Model price mix | 1.16 | 1.11 | ×0.95 | −7% |
  | **Cost** | | | **×1.98** | |

  It also showed chunks per answer prompt going from 4.9 to 7.9, agent calls per request flat at 2.0, and 88% of
  the increase in the `answer` calls. Undoing the two changes cut the cost to **×0.53** of v2, back to v1's level
  apart from the extra traffic.
- **The three changes I would try first**, in this order, each only if the report points at it:
  1. **Get the cache hits back** (repeatable decoding for factual answers, and the provider's prompt caching for the
     fixed part of the prompt);
  2. **Send fewer tokens per call** (fewer or shorter chunks, a relevance cut-off, a shorter system prompt, a cap
     on answer length);
  3. **Bound the agent loop and retries**, and route questions that don't need SQL away from the agent, so they use
     the cheaper model.
- **Proving the gate scores didn't drop:**
  - Run the release gate on each change. It compares every question with the accepted baseline, not just averages,
    and identical runs give identical results ([answer 4](04-gate-noise.md)), so a newly failing question is real.
  - **The gate set alone is not enough for retrieval changes.** Cutting to 3 chunks passed the gate, 74 of 74, but
    lost 3 of 29 answers on the 40 paraphrased questions ([answer 9](09-paraphrased-questions.md)). Identifier
    questions are too easy for retrieval to notice. For changes that touch retrieval depth, the proof has to
    include a set that can fail.

## 1. Finding where the money went

The order I would follow at the client:

1. **Reconcile the logs with the invoice first.** Sum `llm_usage` per day and model at the provider's prices, and
   compare with the bill's daily totals per model.
   - If they don't match, the money went somewhere the logs don't see: embeddings for re-indexing, a second
     environment, another team's key, or calls outside the request path.
   - That is the first finding, before any tuning.
2. **Split the cost into the five factors**, comparing the period before launch with the period after.
   - Use release tags if every row carries one (here: `DOCASSIST_RELEASE`), or two time ranges.
   - The factor that moved most is where to look; factors that didn't move are ruled out. In the run above, the
     agent loop, retries and the model change are all ruled out by numbers, not by opinion.
3. **Break down the factor that moved**, by path, purpose, model and user. Look at distributions, not just means:
   one user with a script, or an agent session that hits the step limit every time, shows up in the maximum and
   the top users long before it moves the mean.
4. **Find the change that caused it.** The release tag on each row lines the jump up with a deploy. Then diff the
   configuration between the two releases: here, `top_k` and `gen_temperature`.

The report from step 2, for the run above, is in
[cost-report-v1-v2.md](../../eval/studies/cost-report-v1-v2.md). It's produced by
[usage.py](../../docassist/usage.py), and its arithmetic is tested in [test_usage.py](../../tests/test_usage.py):

- the factors multiply to the cost ratio;
- each kind of change is blamed on the right factor;
- every answer and agent step writes a row;
- a failed write doesn't fail the request.

**How the factors are defined:**

- **Requests:** distinct request ids (an agent session counts as one request).
- **Model calls per request:** retries and agent steps raise it.
- **Share of calls not served by the cache:** a cached call costs nothing.
- **Tokens per paid call, priced at one reference price:** separates "more tokens" from "dearer tokens".
- **Model price mix:** the actual cost divided by that reference cost.
- **"Share of the change"** is each factor's log divided by the log of the total ratio, so the shares add up to
  100%. It means nothing when the total barely moves: v1 → v2-fixed is ×1.05, and its shares read 195% and −84%.

## 2. The simulated launch

[cost_sim.py](../../docassist/evaluation/cost_sim.py) generates the traffic, and `docassist costsim` runs it. The
model calls are real (local qwen models); only the traffic is simulated.

**Traffic:**

- Ask requests are drawn from the gate set's questions and the 40 paraphrased questions. 15% go to 10 popular
  questions, so about 30% of questions repeat within a period.
- A few agent requests come from five users with different roles.
- Each period starts with an empty answer cache.

**Prices** are in [eval/prices.yaml](../../eval/prices.yaml). They are **illustrative**: the local models cost
nothing per token, so the file uses example hosted prices, as in [answer 5](05-latency-and-cost.md). The ratios
don't depend on them much: only the price-mix factor does.

| Period | Settings | Requests | Cost per 1,000 requests (illustrative) |
|---|---|---|---|
| v1 | as shipped: 5 chunks, temperature 0 | 88 | $0.128 |
| v2 | 8 chunks, temperature 0.3, +10% traffic | 97 | $0.230 (×1.98) |
| v2-fixed | v2's traffic, 5 chunks, temperature 0 | 97 | $0.122 (×0.53 of v2) |

**Why tokens rose ×1.33 when chunks rose ×1.6:** the system prompt and the question are a fixed part of every
prompt.

**Why the cache loss is so expensive:** it is invisible in the configuration diff. "temperature 0.3" doesn't say
"cache off". It shows up in the report as the largest factor.

## 3. Three changes to try first

Ordered by how often each is the cause, how cheap it is to undo, and how safe it is for quality. Each is tried only
if step 2 points at it.

1. **Restore or raise cache hits.**
   - Keep decoding greedy (temperature 0) for factual answers. The gate showed no quality difference at 0.3
     (74/74 either way, below), so the higher temperature bought nothing.
   - Use the provider's prompt caching for the fixed system prompt.
   - Permission safety: the answer cache here is keyed on the whole prompt, including the retrieved chunks. Two
     users who can see different documents get different prompts, so a cached answer can't cross a permission
     boundary. Any cache added at the client must keep that property: key on what the model saw, never on the
     question alone.
2. **Send fewer tokens per call.**
   - Go back to the chunk count that the gate and the paraphrased set support (5 here), or add a relevance
     cut-off, so weak chunks don't ride along.
   - Shorten the system prompt, and cap the answer length (`max_tokens`).
   - Prove each step with the two question sets (section 4).
3. **Bound the agent loop and retries; route to the cheaper path.**
   - The loop already stops at 6 steps and on a repeated identical call.
   - At the client I would add three things:
     - an alert when sessions hit the step limit;
     - a retry budget per request;
     - routing, so questions that need no SQL use the RAG path and the small model, not the agent and the larger
       one.
   - In the simulated launch the report showed the agent flat (2.0 calls per request in every period), so this
     one wasn't needed there.

## 4. Proving the gate scores didn't drop

Each change is run through the release gate ([cost-gate-runs.json](../../eval/studies/cost-gate-runs.json) has the
run ids and metrics): 74 questions, floors, a regression check against the baseline, and a
question-by-question comparison with a sign test. The gate's noise study showed that identical runs give
identical results, so any newly failing question is a real effect.

| Setting | Gate set (74) | Newly failing vs baseline | Paraphrased set (40): answers correct | Recall@5 |
|---|---|---|---|---|
| 5 chunks, temperature 0 (shipped, = v2-fixed) | 74/74 | — | 29/40 | 0.85 |
| 8 chunks, temperature 0.3 (v2) | 74/74, PASS | 0 | 29/40 | 0.85 |
| 4 chunks | 74/74, PASS | 0 | — | — |
| 3 chunks | 74/74, PASS | 0 | **26/40** | **0.65** |

**What this proves:**

- **v2 cost twice as much and bought nothing.** The extra chunks and the higher temperature didn't change a single
  answer on either set (false refusals on the paraphrased set even rose slightly, 0.125 → 0.15). So undoing them
  is safe: v2-fixed *is* the shipped configuration, with its baseline.
- **Going further needs the harder set.** Cutting to 3 chunks would save more tokens, and the gate set lets it
  through. But the paraphrased set loses 3 correct answers, and recall drops from 0.85 to 0.65: questions that
  describe a document need more than three chunks to find it. **The proof for a cost cut must include questions
  that the cut can break.** Identifier questions can't break on retrieval depth.
- **What I would add to the gate:** the paraphrased set as a *paired* regression check (no newly failing
  questions against its own baseline), not as a floor, since its absolute scores are below the gate's floors by
  design. Then a cost change that weakens retrieval fails in CI, not at the client.

## 5. Limits

- **Simulated traffic, one seed.** About 100 requests per period, and 30% repeats. Real repeat rates decide how
  much the cache is worth; measure them from the log before promising savings.
- **Illustrative prices.** Real providers also discount cached input tokens rather than making them free. The
  report's price file takes any price per model; a discount for cached input would be a small extension.
- **The local cache stands in for provider-side caching.** The arithmetic is the same: a call not paid for, or paid
  at a discount.
- **The log covers model calls for requests only.** Embeddings for indexing, the database tier and egress are
  separate lines on a bill. That is why step 1 reconciles with the invoice first.

## Reproduce

```bash
uv run docassist init                                   # creates llm_usage
uv run docassist costsim                                # three periods: v1, v2, v2-fixed (~15 min, local models)
uv run docassist costreport --a v1 --b v2               # -> eval/studies/cost-report-v1-v2.md / .json
uv run docassist costreport --a v2 --b v2-fixed
DOCASSIST_GEN_TEMPERATURE=0.3 uv run docassist eval --gate --top-k 8 --label cost-v2
uv run docassist eval --gate --top-k 3 --label cost-topk3
uv run docassist eval --questions eval/paraphrase.jsonl --top-k 3 --label para-k3
```
