**Cost v1 → v2-fixed: ×1.05** ($0.128 → $0.122 per 1,000 requests)

| Factor | v1 | v2-fixed | ×change | share of the change |
|---|---|---|---|---|
| requests | 88.00 | 97.00 | ×1.10 | 195% |
| model calls per request | 1.09 | 1.09 | ×1.00 | 3% |
| share of calls not served by the cache | 0.71 | 0.68 | ×0.96 | -84% |
| tokens per paid call (at a fixed price) | 806.04 | 807.56 | ×1.00 | 1% |
| model price mix | 1.16 | 1.15 | ×0.99 | -16% |

(The tokens row shows prompt tokens per paid call; its ×change also includes completion tokens.)

Chunks per answer prompt: 4.89 → 4.88; agent model calls per agent request: 2.00 → 2.00 (max 2 → 2)

| by path | cost v1 | cost v2-fixed | share of the increase |
|---|---|---|---|
| agent | $0.0032 | $0.0032 | 0% |
| ask | $0.0081 | $0.0087 | 100% |

| by purpose | cost v1 | cost v2-fixed | share of the increase |
|---|---|---|---|
| agent_step | $0.0032 | $0.0032 | 0% |
| answer | $0.0081 | $0.0087 | 100% |

| by model | cost v1 | cost v2-fixed | share of the increase |
|---|---|---|---|
| qwen2.5:1.5b | $0.0081 | $0.0087 | 100% |
| qwen2.5:3b | $0.0032 | $0.0032 | 0% |

