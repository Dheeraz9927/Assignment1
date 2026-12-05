# 4. How much do the scores move between identical runs?

> The release gate uses 64 questions and an LLM judge. If the same build runs five times, how much do the scores
> move, and how do you keep the gate from failing or passing on noise?

## Short answer

- **The gate has no LLM judge.** Every metric is computed by deterministic code from the answer: are the expected
  facts present, is the right document cited, is each sentence supported by the cited text, are the right
  questions refused, has nothing leaked? The grading adds no randomness. The only random component is the model
  that writes the answers.
- **Measured: the same build, 5 runs, every cache off. All 10 gate metrics were identical in every run.** I also
  ran it 5 more times at temperature 0.7, switching sampling on deliberately. The model worded 37 of 64 answers
  differently, but the facts, citations and refusals did not change. Every run passed 64/64.
- **There are two kinds of noise, and the 64-question set has two weaknesses:**
  1. **Run-to-run noise** (the same build, run again) is zero for the grading and the model. What does move scores
     is infrastructure: a rebuilt vector index, and a different machine.
  2. **Sampling noise** (which 64 questions happen to be in the set) is real, and repeat runs cannot reveal it.
     48 of 48 correct means "at least about 93%" with 95% confidence, not "exactly 100%".
- **What I added to the gate while answering**, following published guidance on eval statistics:
  1. **error bars** on every metric;
  2. a **question-by-question comparison** with the baseline run, which catches changes that averages hide;
  3. **re-check on fail**, so a one-off bad answer does not block a release while a real regression still does.

  On the deliberately broken build (hybrid search off), the new checks behaved as intended: 9 questions newly
  failing, 0 newly passing (sign test p = 0.002), and all 9 failures reproduced on re-check.

## 1. Measured: the same build, run 5 times

`docassist stability --runs 5 --temperature T` evaluates the unchanged build T times on the same machine, with the
LLM response cache and the query-embedding cache **off**, so every answer is generated fresh. Results are in
[eval/studies/stability-t0.0.json](../../eval/studies/stability-t0.0.json) and
[stability-t0.7.json](../../eval/studies/stability-t0.7.json).

| | Temperature 0 (the gate's setting) | Temperature 0.7 (sampling on, deliberately) |
|---|---|---|
| Questions passed per run | 64, 64, 64, 64, 64 | 64, 64, 64, 64, 64 |
| Gate verdict per run | PASS ×5 | PASS ×5 |
| Range of each of the 10 gate metrics | **0.000** | **0.000** |
| Questions whose pass/fail changed | 0 | 0 |
| Answers whose *wording* changed between runs | 2 of 64 | 37 of 64 |

- **At temperature 0,** two multi-document answers were worded differently in the **first** run after the model
  loaded, and only then. Runs 2–5 were byte-identical. This matches published findings: temperature 0 is not
  bit-exact, because floating-point results depend on the order of operations inside the model server.
- **At temperature 0.7,** up to 5 phrasings appeared for one question. The facts and sources did not change.

The metrics check facts and sources, not phrasing, so wording noise does not reach the gate.

*An earlier version of this measurement showed groundedness moving by up to 2 points. That came from a bug in my
metric, which checked answers against a 400-character preview of each cited chunk (details in answer 2). After
the fix, groundedness is 1.000 in all ten runs.*

## 2. Where noise actually comes from

| Source | Measured effect | Reaches the production gate? |
|---|---|---|
| LLM wording, temperature 0 | 2 of 64 answers reworded in one run; metrics unchanged | No |
| LLM wording, temperature 0.7 | 37 of 64 reworded; metrics unchanged | No, and the gate runs at 0 |
| **Vector index build** | Two builds of near-identical chunks gave vector-only recall@5 of 0.688 and 0.813: **up to 6 of 48 questions**. With exact search, both scored 0.813 (answer 2) | **No:** the gate uses hybrid search, which scored 1.000 on every build, because keyword search finds the exact identifiers |
| **Different machine** | The deliberately broken build: 55/64 on my laptop, 53/64 on the GitHub runner | Yes in principle, so the baseline must come from the gate's own runner type |
| **Which 64 questions** (sampling) | Correctness 48/48 → 95% interval 0.93–1.00; at 39/48 → 0.68–0.90 | Yes: it limits how small a difference the gate can resolve |
| The grader | Deterministic code | No |

*Correction to my first version of this answer, which put index noise at "1–2 questions". That came from
rebuilding one index. The chunk-size study (answer 2) compared different builds through the approximate index and
measured up to 6 questions in vector-only search. Exact search removes this noise entirely.*

## 3. What I added to the gate

### Error bars on every metric

Each metric in the gate report now shows a **95% interval** for the sampling uncertainty:
- a Wilson interval for yes/no metrics (correctness, refusals, recall@5 with one expected document);
- mean ± 1.96 standard errors for graded metrics.

A recent gate run:

| Metric | Value | 95% interval |
|---|---|---|
| answer_correctness | 1.000 | 0.93–1.00 (48 questions) |
| refusal_accuracy | 1.000 | 0.81–1.00 (16 questions) |
| citation_recall | 0.896 | 0.84–0.95 |

This makes the limits of 64 questions visible to whoever reads the report. For example, the 16 refusal questions
can only show that refusal accuracy is above about 81%.

### Question-by-question comparison with the baseline

The baseline now stores each question's pass/fail as well as the averages (`eval/baseline.json`). Every gate run
lists the questions that **newly fail** and **newly pass** compared with it:
- **The gate fails if more than 2 previously passing questions now fail.** This catches a change that fixes 3
  questions and breaks 3 others: the averages stay flat, but the new check fails.
- It is also the statistically stronger comparison. Both runs ask the same questions, so comparing outcomes
  question by question (a paired test) removes the question-to-question variation that dominates a comparison of
  two averages. The report includes an exact sign test (McNemar) on the changed questions.

### Re-check on fail

A failed answer is asked **twice more**, with the response cache off. It counts as failed unless both re-asks
pass, so a single failure is outvoted only 2 to 1.
- Permission leaks are **never** re-checked: one leak fails the release, and a leak in any re-ask is kept.
- Deterministic failures, such as the right document not being retrieved, simply fail again, so a real
  regression is not hidden.
- The first failure stays recorded in the report either way.

### Result on the deliberately broken build (hybrid search off)

| Check | Baseline build | Hybrid off |
|---|---|---|
| Questions passed | 64/64 | 55/64 |
| answer_correctness, 95% interval | 0.93–1.00 | 0.68–0.90 (no overlap) |
| Newly failing / newly passing | 0 / 0 | **9 / 0**, sign test p = 0.002 → **FAIL** |
| Re-checked, cleared | 0, 0 | 9, **0**: every failure reproduced |
| Gate | PASS | **FAIL** (9 checks) |

Reports: [eval/studies/gate-baseline-paired.json](../../eval/studies/gate-baseline-paired.json) and
[gate-no-hybrid-paired.json](../../eval/studies/gate-no-hybrid-paired.json). The logic is covered by tests in
[tests/test_metrics.py](../../tests/test_metrics.py): hand-checked intervals, the "3 fixed, 3 broken" case, the
sign test, and the re-check rules.

## 4. How the gate avoids failing or passing on noise

1. **Deterministic grading.** Re-scoring the same answers always gives the same numbers.
2. **A pinned generator:** temperature 0, a fixed seed, a fixed context size and a fixed model tag, recorded in
   each run's config.
3. **No tolerance where noise is impossible:** `leakage_count` has a ceiling of 0, and leaks are never re-checked.
4. **A regression margin wider than the noise and narrower than real regressions:**
   - the gate fails a metric that drops **more than 5 points** below the baseline. With 48 answerable questions,
     1 question ≈ 2.1 points, so the gate tolerates 2 questions and fails at 3;
   - measured noise: 0 questions on the same machine, 2 across machines. Index-build noise of up to 6 questions
     affects vector-only search, which the gate does not use;
   - a real regression, switching off hybrid search, cost **9 questions locally and 11 in CI** and failed clearly.
5. **The paired check** catches regressions that averages hide.
6. **Re-check on fail** stops a one-off generation failure from blocking a release.
7. **Absolute floors:** even a slow drift inside the margin on each release eventually hits a floor.
8. **The baseline comes from the same runner type.** The cross-machine difference was the largest measured
   effect, so the baseline should be the last green CI run on `main`, not my laptop.

## What I would still do

- **Grow the question set.** 64/64 passing means the true failure rate is at most about 4.7% with 95% confidence
  (the "rule of three": 3/64). Published guidance agrees that once run-to-run noise is small, more questions help
  more than more repeats. About 300 questions would bound the failure rate near 1%. Generated questions can supply
  them cheaply, as in the 1,000-question benchmark in answer 5, with hand-reviewed answers for a subset.
- **Cluster the error bars.** Many questions come from the same document template, and published work shows
  clustered standard errors can be much wider than naive ones.
- **Pin the model by content digest,** not only by tag (`ollama show` returns it), so a silently re-published tag
  cannot shift the baseline.
- **Store the CI baseline automatically:** a step on `main` that saves the green run's report as the next baseline.
- **If vector-only metrics are ever gated** (for example on paraphrased questions without identifiers), measure
  them with exact search, so the score reflects the embeddings and not the luck of the index build.

## If an LLM judge is ever added

Some qualities, such as tone, completeness and answers worded very differently from the reference, are hard to
check deterministically. If a judge were added, I would:
- run it at temperature 0 with a pinned model digest, scoring each answer 3 times and taking the majority;
- calibrate it first against about 100 human-labelled answers and report its agreement rate;
- keep it **advisory** until its own run-to-run variance is measured the same way as above, then gate on it with a
  margin set from that variance;
- never let the judge decide security outcomes (leaks, refusals), which stay deterministic.

**Sources:**
- [Anthropic: A statistical approach to model evaluations](https://www.anthropic.com/research/statistical-approach-to-model-evals)
  and the paper [Adding Error Bars to Evals (arXiv 2411.00640)](https://arxiv.org/abs/2411.00640)
- [Why LLM eval scores change: measure variance before setting thresholds](https://oneuptime.com/blog/post/2026-08-31-measure-llm-eval-variance-thresholds/view)
- [Do repetitions matter? Strengthening reliability in LLM evaluations (arXiv 2509.24086)](https://arxiv.org/html/2509.24086v1)
- [Non-determinism of "deterministic" LLM settings (arXiv 2506.09501)](https://arxiv.org/pdf/2506.09501v2)
- [Your LLM evals are a flaky test suite: treat them like one](https://dev.to/aiexplore369zoho/your-llm-evals-are-a-flaky-test-suite-treat-them-like-one-o6k)
