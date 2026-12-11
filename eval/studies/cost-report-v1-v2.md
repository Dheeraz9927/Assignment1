**Cost v1 → v2: ×1.98** ($0.128 → $0.230 per 1,000 requests)

| Factor | v1 | v2 | ×change | share of the change |
|---|---|---|---|---|
| requests | 88.00 | 97.00 | ×1.10 | 14% |
| model calls per request | 1.09 | 1.09 | ×1.00 | 0% |
| share of calls not served by the cache | 0.71 | 1.00 | ×1.41 | 51% |
| tokens per paid call (at a fixed price) | 806.04 | 1,127.75 | ×1.33 | 42% |
| model price mix | 1.16 | 1.11 | ×0.95 | -7% |

(The tokens row shows prompt tokens per paid call; its ×change also includes completion tokens.)

Chunks per answer prompt: 4.89 → 7.88; agent model calls per agent request: 2.00 → 2.00 (max 2 → 2)

| by path | cost v1 | cost v2 | share of the increase |
|---|---|---|---|
| agent | $0.0032 | $0.0045 | 12% |
| ask | $0.0081 | $0.0179 | 88% |

| by purpose | cost v1 | cost v2 | share of the increase |
|---|---|---|---|
| agent_step | $0.0032 | $0.0045 | 12% |
| answer | $0.0081 | $0.0179 | 88% |

| by model | cost v1 | cost v2 | share of the increase |
|---|---|---|---|
| qwen2.5:1.5b | $0.0081 | $0.0179 | 88% |
| qwen2.5:3b | $0.0032 | $0.0045 | 12% |

