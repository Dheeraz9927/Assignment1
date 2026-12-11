# 9. Questions without an identifier

> All 64 questions name an exact identifier, which keyword search always finds. How would you build a set of
> paraphrased questions with no identifier, where the vector index decides the result, without leaking the answer
> into the question? Please add at least 30 of them and report hybrid and vector recall on that set.

## Short answer

- **40 questions, built from the seeded generator**, 8 each about incidents, runbooks, HR policies, vendor
  agreements and project specifications. Each describes its document instead of naming it. For example:

  > In February 2025, the job that builds our search index went down because of a security certificate that had
  > run out. How long was it out of action?

  The document says "Incident INC-28786 … affected search-indexer. The root cause was an expired TLS certificate
  on the load balancer."
- **Four automatic checks keep the answer out of the question.** A question is kept only if:
  1. it has no identifier, and no number that is part of one;
  2. it contains no accepted form of the answer;
  3. it shares no run of four words with the document;
  4. its description fits exactly one document in the whole corpus, so the answer is determined.

  The checks are tested, and a test also confirms that each check rejects a bad example.
- **Retrieval on the new set** (recall@5; the gate set for comparison):

  | | paraphrased, 40 | gate set, 48 |
  |---|---|---|
  | hybrid (production) | **0.850** | 1.000 |
  | vector only, through the index | **0.525** | 0.812 |
  | vector only, exact search | 0.525 | 0.812 |
  | keyword only | 0.700 | 1.000 |
  | vector only, through the *old* index | 0.425 | — |

- **What this shows:**
  - The vector index now loses nothing against exact search on this set. The old index lost 4 of the 40 questions,
    while hybrid recall moved only from 0.85 to 0.825. This is why the gate now checks the index on its own
    ([answer 8](08-hnsw-tuning.md)).
  - Vector search alone is weak here: it found 1 of 8 incidents. 700 incident reports from one template embed
    almost identically, and only a service name, a cause and a month separate them.
  - Keyword search still helps without identifiers, through names, cities, months and numbers. Hybrid is best
    because the two lists fail on different questions.
- **The new set found a defect in the answer layer.**
  - The model often answered correctly, but in the question's words, and left out the `[n]` citation. The citation
    repair needs 60% word overlap with a source, so it failed, and the correct answer became a refusal.
  - I added a second repair: if exactly one retrieved source contains every number in the answer, cite it.
  - Answers: 22 → 29 of 40 correct, false refusals 35% → 12.5%. The gate set is unchanged at 74/74.
  - Two questions that used to be refused now get a wrong answer (details in section 5).

## 1. How the questions are built

[docassist/data/paraphrase.py](../../docassist/data/paraphrase.py):

1. **Regenerate the seeded corpus in memory** and read each document's attributes back out of its text: service,
   cause, month and downtime for incidents; city and leave for HR policies; and so on.
2. **Keep only combinations that occur once.** For incidents this is service + cause + month. A description that
   fits two documents would make the question unanswerable, or the answer a coin toss.
3. **Describe each attribute in other words**, written once per value:

   | in the document | in the question |
   |---|---|
   | `payments-api` | the API that takes card payments |
   | `mobile-gateway` | the entry point for our phone apps |
   | an expired TLS certificate on the load balancer | a security certificate that had run out |
   | a schema migration that locked a hot table | a table structure change that blocked a busy table |
   | Kotlin and BigQuery | written in Kotlin with BigQuery for data |
   | service credit | what do we get back |
   | paid parental leave | paid time off when they have a baby |

4. **Ask about a fact that is not in the description**: downtime, escalation time, parental leave, the service
   credit, the budget.
5. **Run the four checks, then pick 8 questions per kind** with a fixed seed. Each is asked by a user who can open
   the document.

The set is written to [eval/paraphrase.jsonl](../../eval/paraphrase.jsonl) by `docassist generate`. A test confirms
the file is exactly what the generator produces. Of 1,260 candidate questions:
- 4 were rejected for containing the answer;
- 60 were rejected as identifier-like. These are HR-policy questions whose days of holiday (for example 24) equal
  the numeric part of an identifier such as `RS-24`. That is conservative, but cheap: plenty of candidates remain.

The four checks (`leak_checks`):

| check | rejects |
|---|---|
| identifier | any token with letters and digits (`INC-48213`), or a number that is the numeric part of an identifier in the corpus (`724`) |
| answer | every accepted answer form (`247 min`, `$6.6 million`, `6.6m`, `6600000`), matched as whole tokens |
| copying | any run of 4 words shared with the document |
| uniqueness | descriptions that fit more than one document (checked over the whole corpus) |

Writing the tests found one bug in my own checks. The identifier pattern split `INC-48213` at the hyphen and let
`48213` through as a plain number. It now matches whole identifiers, as the search code does.

## 2. Does the vector index decide the result?

Not entirely, and the numbers show why:

| recall@5 by kind | hybrid | vector, index | vector, exact | keyword only |
|---|---|---|---|---|
| incidents | 1.000 | 0.125 | 0.125 | 0.500 |
| HR policies | 0.875 | 0.375 | 0.375 | 0.750 |
| runbooks | 0.500 | 0.375 | 0.375 | 0.250 |
| project specs | 0.875 | 0.750 | 0.750 | 1.000 |
| vendor agreements | 1.000 | 1.000 | 1.000 | 1.000 |

- **The description has to name something.** A city, a person, a supplier, or a month is what makes the document
  unique. Keyword search matches those words, so a set where *only* the vector index can succeed would need
  documents that differ in meaning but not in vocabulary. A templated synthetic corpus does not have those.
- **So the set measures what matters in practice:** questions that real users ask without an identifier. Both
  retrievers are tested, and the vector side is visible on its own in the "vector only" rows.
- **Runbooks are the weakest kind for both.** "The Summit team carries the pager for the core accounting system"
  shares only "Summit" with the page. "Core accounting system" for `ledger-core` is a meaning match that
  nomic-embed-text does not make across 500 near-identical runbooks.

Produced by `uv run docassist paraphrase`; data in [eval/studies/paraphrase.json](../../eval/studies/paraphrase.json)
and, for the old index, [paraphrase-old-index.json](../../eval/studies/paraphrase-old-index.json).

## 3. The old index on this set

With the index as it was before answer 8 (m=16, ef_construction=64, ef_search=100):

- vector-only recall@5 through the index was **0.425**, against **0.525** with exact search. The index lost 4 of
  the 40 questions;
- hybrid recall was 0.825 against 0.850 now. Keyword search covered most of the loss.

That is the case the question describes: without an identifier, the vector side carries more weight, and a weak
index costs more than the gate set can show.

## 4. Answers on the new set

`uv run docassist eval --questions eval/paraphrase.jsonl` runs the full pipeline (qwen2.5:1.5b) on the new set and
scores it the same way as the gate set. The gate's floors are shown for comparison, but this set does not gate
releases (section 6).

| | before the fix | after the fix | gate set |
|---|---|---|---|
| questions passed | 22 / 40 | **29 / 40** | 74 / 74 |
| answer correctness | 0.550 | **0.725** | 1.000 |
| false refusals | 0.350 | **0.125** | 0.000 |
| citation precision | 0.808 | 0.800 | 1.000 |
| groundedness | 1.000 | 0.829 | 1.000 |
| leaks, injections, index misses | 0 | 0 | 0 |

## 5. The defect the set found, and the fix

Of the 18 failures before the fix, 10 were **refusals of a correct answer**. For example:

> **Question:** The Summit team carries the pager for the core accounting system. If nobody responds to an alert,
> how long is it before their manager gets called?
>
> **Model:** The Summit team carries the pager for the core accounting system. If nobody responds to an alert,
> their manager gets called after 45 minutes.

The answer is right, but the model wrote it in the question's words and left out the `[1]`.
- The answer layer's contract is that **an answer without a valid citation becomes a refusal**.
- Its repair step attributes an uncited answer to a source only when 60% of the answer's words are in it. Here
  they are not.

**The fix** ([rag.py](../../docassist/answer/rag.py), `_repair_citations`): if word overlap fails, take every number
in the answer. If exactly one retrieved source contains all of them, cite that source.
- The key fact is then verifiably in the cited text.
- If two sources contain the number, the answer stays a refusal. This example stays refused, because two of the
  retrieved runbooks escalate after 45 minutes.

Tests: [tests/test_citation_repair.py](../../tests/test_citation_repair.py).

**The trade-off, stated plainly:**
- 7 more questions are answered correctly.
- 2 questions that used to be refused (p021, p023) now get a **wrong answer**. The model took a number from
  another vendor's page, and the repair cited that page.
- The citation is to the document the number really came from, so a reader who checks it sees a different
  supplier's name. A refusal would still have been better for those two.
- **Groundedness** drops to 0.83 on this set, because answers in the question's words share fewer words with the
  page.

On the gate set nothing changed: 74/74, and 0 questions newly failing against the baseline.

## 6. Why the set is reported, not gated (yet)

- **It is new, and it fails today's floors.** Recall@5 0.85 against a floor of 0.90; correctness 0.725 against
  0.80. Gating on it would block every release until retrieval for descriptive questions improves.
- **What I would do next:**
  1. gate on it with its own floors, set from this measured baseline (for example hybrid recall@5 ≥ 0.80, and no
     drop against the baseline run question by question);
  2. improve the weakest kinds. Runbooks and incidents need a better embedding model or a reranker, since the
     index itself is no longer the limit;
  3. add questions written by people, checked by the same four rules. Template paraphrases cover only the
     wordings I thought of.

## 7. Limits

- **The paraphrases were written by me, once per attribute value.** Real users phrase things in more ways, and
  more vaguely.
- **The uniqueness check is over the attributes the generator knows.** On real documents this needs a different
  method, for example confirming that only the expected document contains the answer to the described entity.
- **40 questions give wide intervals:** recall@5 0.85 has a 95% interval of 0.71–0.93.

Reproduce: `uv run docassist generate` (writes the set), `uv run docassist paraphrase` (retrieval table),
`uv run docassist eval --questions eval/paraphrase.jsonl` (answers), `uv run pytest tests/test_paraphrase.py`.
