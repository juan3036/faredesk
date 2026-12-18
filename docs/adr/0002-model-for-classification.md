# ADR 0002: Use Claude Haiku 5.5 with low effort and prompt v2 to triage messages

- **Status:** Accepted
- **Date:** 2026-12-18

## Context

`faredesk triage` classifies each customer message by `request_type` and decides whether a person must review it (`needs_human`). We have two system prompts: `prompts/triage_v1.md`, and `prompts/triage_v2.md`, which adds few-shot examples. We need to choose a model, an effort level and a prompt version for this task.

`faredesk triage-eval` ran every combination of model, effort and prompt over the same 15 labeled messages (`evals/triage_set.jsonl`). Results from `evals/results/h1_triage.md`:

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

Cost counts input and output tokens only. Latency is the API call only.

## Decision

Triage uses `claude-haiku-5-5` with `low` effort and prompt `v2`.

- **Accuracy does not separate the options.** Every combination classified 15/15 messages correctly with no failures, so a more expensive model buys nothing here. Sonnet costs about 15 to 20 times more per message than Haiku.
- **v2 is the fastest Haiku option.** With low effort, v2 has a p50 of 1710 ms against 2154 ms for v1, and a p95 of 2304 ms against 3386 ms.
- **v2 costs a little more.** Its few-shot examples add input tokens: $0.000656 per message against $0.000520 for v1, about 26% more. We accept this for the lower latency.

## Alternatives considered

- **Haiku, low, v1:** the cheapest option, with the same accuracy. Rejected for now because it is slower. It becomes the better choice if volume grows a lot (see Consequences).
- **Haiku, medium effort:** no accuracy gain, slightly higher cost, and v1 with medium effort has the worst p95 (5729 ms).
- **Sonnet 5.5 (any effort or prompt):** same accuracy at 15 to 20 times the cost and with higher p50 latency. Rejected.

## Consequences

- **Positive:** the cheapest model tier and the lowest typical latency, with no measured loss of accuracy.
- **Negative:** at high daily volume the extra cost of v2 adds up. At $0.000136 more per message, 10,000 messages a day cost about $5.20 with v1 and $6.56 with v2, or about $41 more over 30 days. The gap grows linearly with volume.
- **Watch `needs_human`:** Haiku low v2 escalated one more message than v1 (msg-018). That message reports a flight cancellation the customer never asked for, so escalating it is defensible. The eval set has no expected `needs_human` labels yet, so we cannot say which behavior is correct. Escalations matter because each one costs agent time, and a missed escalation can cost more than an unnecessary one.
- **Limits of the evidence:** 15 messages is a small set and every option scored 100%. The set does not yet tell the options apart on hard cases.
- **Revisit** if daily volume makes the v1/v2 cost gap significant (switch to v1), if a larger or harder eval set shows accuracy differences, or if `needs_human` rates diverge on real traffic.
