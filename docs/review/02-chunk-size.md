# 2. Chunk size: 120/25 against other settings

> Chunks are 120 tokens with an overlap of 25. Please send recall at 5 and MRR for at least two other settings,
> such as 300 with 50 and 500 with 100, on the same 64 questions, and explain which setting you chose and why.

## Short answer

- I tested **seven settings** on the same 64 questions:
  - the four sizes 60/10, 120/25, 300/50 and 500/100;
  - three variants of 120 suggested by published chunking studies: **no overlap** (120/0), and **sentence-aware**
    splitting with and without overlap.
- **120/25 stays.** On long documents, chunks of about 120 words find the right document clearly more often than
  300- or 500-word chunks (recall@5 0.67 against 0.59 and 0.58, MRR 0.56 against 0.44 and 0.50). They also need a
  third of the prompt tokens that 500/100 needs, at half the latency.
- **Two corrections to the premise, which change how to read the numbers:**
  1. The sizes are in **words**, not tokens (roughly 1.3 tokens per word for English).
  2. The original documents average only 82 words, so at 300 and 500 words every document is a single chunk and
     the settings cannot differ. I therefore also built a **long-document corpus** (868 words on average) with the
     same facts and questions.
- **The full system scores 1.00 at every setting.** Every eval question names an exact identifier (for example
  `HR-POL-724`), and keyword search finds it however the text is chunked. So I measured chunking where it actually
  acts, in **vector-only retrieval**, and with **exact nearest-neighbour search**. The approximate index added more
  noise than the chunking differences themselves (details below).
- **Honest limits:** among the 120-word variants, and 60/10, the differences are 1–2 questions out of 48, which 64
  questions cannot separate. Dropping the overlap (120/0) gave nearly the same quality with 18% fewer chunks, so
  it is a reasonable cheaper option to validate on real documents.

## Results

Every setting has its own index database, built by the normal indexer and scored by the same gate code
(`docassist sweep`). Three views of each setting:
- **Full system:** hybrid keyword + vector search with LLM answers, as in production. It scored recall@5 1.00, MRR
  1.00 and answer correctness 1.00 for **every** setting on both corpora, so it is not repeated in the tables.
- **Vector-only, exact search:** keyword and identifier search switched off, and every chunk ranked exactly
  (`DOCASSIST_EXACT_SEARCH`). This isolates what chunking does to the embeddings and is deterministic: a repeated
  run gave identical results.
- **Vector-only, approximate index:** the same, through the production HNSW index.

48 of the 64 questions are answerable (the rest test refusals), so 1 question ≈ 0.02 recall.

### Long-document corpus (868 words per document on average): the deciding comparison

| Setting (words) | Chunks | **Exact recall@5** | **Exact MRR** | Approximate recall@5 | Approximate MRR |
|---|---|---|---|---|---|
| 60/10 | 98,351 | 0.625 | **0.582** | 0.313 | 0.285 |
| **120/25** (chosen) | 52,194 | **0.667** | 0.563 | 0.458 | 0.350 |
| 300/50 | 20,950 | 0.594 | 0.435 | 0.333 | 0.236 |
| 500/100 | 13,468 | 0.583 | 0.497 | 0.271 | 0.206 |
| 120/0 | 42,991 | 0.646 | 0.579 | 0.438 | 0.370 |
| 120/25, sentence-aware | 50,743 | 0.625 | 0.530 | 0.375 | 0.296 |
| 120/0, sentence-aware | 44,529 | 0.604 | 0.513 | 0.313 | 0.236 |

### Original corpus (82 words per document on average)

| Setting (words) | Chunks | **Exact recall@5** | **Exact MRR** | Approximate recall@5 | Approximate MRR |
|---|---|---|---|---|---|
| 60/10 | 10,370 | 0.667 | 0.607 | 0.625 | 0.565 |
| **120/25** | 5,712 | **0.813** | **0.712** | 0.813 | 0.712 |
| 300/50 | 5,540 | 0.813 | 0.712 | 0.771 | 0.670 |
| 500/100 | 5,540 | 0.813 | 0.712 | 0.792 | 0.691 |
| 120/0 | 5,681 | 0.813 | 0.712 | 0.688 | 0.587 |
| 120/25, sentence-aware | 5,593 | 0.792 | 0.705 | 0.771 | 0.684 |
| 120/0, sentence-aware | 5,593 | 0.813 | 0.712 | 0.688 | 0.587 |

With short documents, almost every document fits in one chunk from 120 words up, so with exact search every
setting from 120 words up scores the same (0.813 / 0.712). Only 60/10 is worse: it cuts documents apart.

### Cost of each setting (long corpus, 50 questions each, same machine)

| Setting (words) | Prompt tokens per question | LLM prefill | p50 end to end |
|---|---|---|---|
| **120/25** | **885** | **435 ms** | **0.92 s** |
| 300/50 | 1,702 | 899 ms | 1.34 s |
| 500/100 | 2,529 | 1,394 ms | 1.91 s |

**Sources:**
- [eval/studies/](../../eval/studies/): `sweep-short*.json` and `sweep-long*.json` (`-exact` for exact search,
  `-extra` for the three 120-word variants), with each row's eval run id;
- the long corpus: `docassist generate --long-docs`, which pads each document with generic sections from a
  separate random stream, so the IDs, facts and questions stay byte-identical;
- reproduce everything with [eval/studies/run_chunking.sh](../../eval/studies/run_chunking.sh).

## Why 120/25

1. **Small chunks beat large ones on long documents, in both metrics.**
   - Exact recall@5 is 0.667 at 120/25 against 0.594 at 300/50 and 0.583 at 500/100: about **3–4 more questions
     out of 48** with the right document in the top 5. MRR shows the same (0.563 against 0.435 and 0.497).
   - **Large chunks** mix the fact with several paragraphs of unrelated text, so the single vector stands for
     "a document about governance" more than "the parental-leave policy HR-POL-724".
2. **But not too small.** 60/10 is no better than 120/25 on long documents (recall 0.625, MRR 0.582) and worse on
   short ones (0.667 against 0.813), and it doubles the index (98k chunks). The full system's groundedness also
   dips slightly at 60/10 (0.98 and 0.97 against 1.00): an answer sentence can draw on text split across two
   neighbouring chunks, and only one of them is cited.
3. **Cost and latency scale with chunk size.** Five 500-word chunks are about 2,500 prompt tokens, against 885
   for 120/25: about 3× the input-token cost per question and 2× the median latency, with worse retrieval.
4. **Among the 120-word variants there is no clear winner** on 48 questions:
   - **Overlap:** 120/0 scores 0.646 / 0.579 against 0.667 / 0.563 (one question lower recall, slightly higher
     MRR) with **18% fewer chunks**. The 25-word overlap keeps a fact that falls on a boundary whole in one chunk;
     this test does not show that it pays for its extra chunks, which agrees with a 2026 study that recommends
     little or no overlap.
   - **Sentence-aware splitting** did not help here (0.625 and 0.604). The synthetic documents are made of short,
     uniform sentences, so a fixed word window rarely cuts anything important. Real documents, with long
     sentences, lists and tables, may behave differently.

   I keep 120/25 because it has the best recall, and the evidence for a change is within one or two questions.
   120/0 is the first alternative I would validate on real documents, because of its smaller index.

## The approximate index was noisier than the chunking differences

The first version of this answer compared settings through the production HNSW index, and the short-corpus gaps
looked like a chunking effect. Exact search showed they were not:

- On the short corpus, 120/0 scored 0.688 through the approximate index and **0.813 with exact search**, the same
  as 120/25. The gap of about 6 questions came from how each index happened to be built, not from chunking.
- On the long corpus, **the approximate index loses about 10 of the 48 questions** in vector-only search (0.458
  against 0.667 at 120/25). The loss happens even without the permission filter, so the cause is the HNSW graph
  itself: the long corpus contains many near-duplicate filler passages, which are hard for an approximate index to
  navigate. In an unfiltered test, a stronger index build (`m=32, ef_construction=200`) recovered 8 of those 12
  questions, and a larger search list (`ef_search=400`) matched exact search at about 60 ms per query.

What this means:
- **For this answer:** chunking is compared with exact search, which is deterministic. The approximate figures
  are shown for transparency.
- **For production:** hybrid search hides this today (recall 1.00 at every setting), because the exact
  identifier comes from keyword search. But paraphrased questions without identifiers would depend on the vector
  index. So I would:
  - tune the index build and pgvector's filtered-scan settings;
  - add a standing check that compares approximate against exact vector recall, so an index that silently
    degrades is caught. This is part of answer 4 as well.

## How this compares with published research

- **There is no universal best size.** A 2025 study of chunk size across six datasets (64–1,024 tokens) found the
  best size depends on the documents, the question type and the embedding model. Small chunks (64–128 tokens) won
  for short, fact-based answers, and larger chunks only helped on questions that need broad context. NVIDIA's
  benchmark also found the best size varied by dataset, and summaries of it report 256–512 tokens doing best for
  factual questions and 1,024 tokens or whole pages for analytical ones.
- **Our result fits that pattern.** Our 64 questions are short factual lookups, and 120 words is about 160 tokens.
- **Overlap:** Microsoft measured 25% overlap as slightly better than 10% (recall 43.9 against 43.1), while a 2026
  study on Natural Questions recommends little or no overlap because it inflates the index. Our test found no
  clear benefit (above).
- **Sentence boundaries:** Microsoft and a 2025 study found that respecting sentence boundaries helps. It did not
  here, which I attribute to the uniform synthetic sentences.
- **Limits of this result:** it holds for one embedding model (`nomic-embed-text`) and for factual questions. If
  users ask broad "summarise" or "compare" questions, larger chunks may win.

Sources:
- [Rethinking Chunk Size for Long-Document Retrieval (arXiv 2505.21700)](https://arxiv.org/abs/2505.21700)
- [A Systematic Analysis of Chunking Strategies for Reliable Question Answering (arXiv 2601.14123)](https://arxiv.org/html/2601.14123v1)
- [NVIDIA: Finding the best chunking strategy for accurate AI responses](https://developer.nvidia.com/blog/finding-the-best-chunking-strategy-for-accurate-ai-responses/)
- [Microsoft Learn: Chunk large documents for vector search](https://learn.microsoft.com/azure/search/vector-search-how-to-chunk-documents)
- [Microsoft: Outperforming vector search with hybrid retrieval and ranking](https://techcommunity.microsoft.com/t5/azure-ai-foundry-blog/azure-ai-search-outperforming-vector-search-with-hybrid/ba-p/3929167)
- [Chroma Research: Evaluating chunking strategies for retrieval](https://research.trychroma.com/evaluating-chunking)

## What I would do differently: the eval set should be sensitive to chunking

The full system scores 1.00 at every setting, so **the current gate would not catch a bad chunking change.** The
64 questions all name a unique identifier, which the keyword path always finds. To close that gap:

- **Add paraphrased questions** that describe the document instead of naming its ID, for example "how many
  weeks of parental leave does the Lisbon office policy give?". Track their recall separately in the gate.
- **Gate on vector-only recall as well,** measured with exact search so the check is deterministic.
- **Use the long-document corpus in CI** for the chunking check, since real SharePoint documents are multi-page.
  Building a long-corpus index takes about 15 minutes on this laptop, so this would be a nightly job rather than
  a per-PR one.
- **For production,** re-run this sweep on a sample of the real corpus, with more than 64 questions so that
  differences of one or two questions can be resolved. A heading-aware splitter (by section, then by size)
  usually beats fixed word windows on structured documents and should be in that comparison.

## A bug this experiment found

The first long-corpus run showed groundedness collapsing as chunks grew (0.97 at 60/10 down to 0.34 at
500/100), failing the gate, even though every answer was correct and correctly cited.

- **The cause was in my metric, not the system.** Groundedness was scored against the cited chunk's
  **400-character preview**, the snippet the UI shows, instead of the full chunk text.
- **The effect:** with longer chunks the supporting sentence usually sits after character 400, so grounded answers
  were counted as unsupported. The same bug had kept the original baseline at 0.896 instead of 1.0.
- **The fix:** score against the full cited text, with a regression test
  (`test_groundedness_uses_the_full_cited_chunk_not_the_preview`), and refresh the baseline (groundedness 0.896 →
  1.000; nothing else changed).
- **All results above are from the corrected metric.**
