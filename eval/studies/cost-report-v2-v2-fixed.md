**Cost v2 → v2-fixed: ×0.53** ($0.230 → $0.122 per 1,000 requests)

| Factor | v2 | v2-fixed | ×change | share of the change |
|---|---|---|---|---|
| requests | 97.00 | 97.00 | ×1.00 | -0% |
| model calls per request | 1.09 | 1.09 | ×1.00 | -0% |
| share of calls not served by the cache | 1.00 | 0.68 | ×0.68 | 61% |
| tokens per paid call (at a fixed price) | 1,127.75 | 807.56 | ×0.75 | 45% |
| model price mix | 1.11 | 1.15 | ×1.04 | -6% |

(The tokens row shows prompt tokens per paid call; its ×change also includes completion tokens.)

Chunks per answer prompt: 7.88 → 4.88; agent model calls per agent request: 2.00 → 2.00 (max 2 → 2)

| by path | cost v2 | cost v2-fixed | share of the increase |
|---|---|---|---|
| agent | $0.0045 | $0.0032 | 12% |
| ask | $0.0179 | $0.0087 | 88% |

| by purpose | cost v2 | cost v2-fixed | share of the increase |
|---|---|---|---|
| agent_step | $0.0045 | $0.0032 | 12% |
| answer | $0.0179 | $0.0087 | 88% |

| by model | cost v2 | cost v2-fixed | share of the increase |
|---|---|---|---|
| qwen2.5:1.5b | $0.0179 | $0.0087 | 88% |
| qwen2.5:3b | $0.0045 | $0.0032 | 12% |

