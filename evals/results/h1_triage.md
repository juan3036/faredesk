# H1 triage eval

15 messages per combination.

| Model | Effort | Prompt | Accuracy | Correct | needs_human | Failures | Total cost | Cost/message | p50 latency (ms) | p95 latency (ms) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| claude-haiku-5-5 | low | v1 | 100% | 15/15 | 3 | 0 | $0.007793 | $0.000520 | 2154 | 3386 |
| claude-haiku-5-5 | low | v2 | 100% | 15/15 | 4 | 0 | $0.009842 | $0.000656 | 1710 | 2304 |
| claude-haiku-5-5 | medium | v1 | 100% | 15/15 | 3 | 0 | $0.009311 | $0.000621 | 2137 | 5729 |
| claude-haiku-5-5 | medium | v2 | 100% | 15/15 | 3 | 0 | $0.009904 | $0.000660 | 1623 | 3174 |
| claude-sonnet-5-5 | low | v1 | 100% | 15/15 | 3 | 0 | $0.144978 | $0.009665 | 2621 | 3822 |
| claude-sonnet-5-5 | low | v2 | 100% | 15/15 | 3 | 0 | $0.190798 | $0.012720 | 2453 | 2971 |
| claude-sonnet-5-5 | medium | v1 | 100% | 15/15 | 3 | 0 | $0.146328 | $0.009755 | 2600 | 3758 |
| claude-sonnet-5-5 | medium | v2 | 100% | 15/15 | 3 | 0 | $0.191038 | $0.012736 | 2560 | 4065 |

Notes:

- Accuracy compares request_type with expected_type. A refusal, parse error or failed request counts as wrong.
- needs_human counts the messages a person would get, including fallback triages.
- Cost uses input and output tokens only. Cost/message divides by the requests with a known cost: a parse error loses the usage.
- Latency is the API call only, measured after waiting for a concurrency slot.
- Per-prediction details: h1_triage_predictions.csv.
