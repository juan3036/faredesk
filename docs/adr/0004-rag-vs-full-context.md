# ADR 0004: Answer policy questions with full context for the current corpus, keep RAG for scale

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

`faredesk` answers support agents' questions about fare rules with citations to numbered sections. There are two implementations that share the `RuleAnswer` schema and the same citation check:

- **RAG** (`answer_policy_question`): retrieves the 5 closest section chunks from pgvector (family filter) and sends them in the user message. A citation is valid when it names a retrieved chunk.
- **Full context** (`answer_full_context`): puts all 7 documents of `data/fare_rules/` (about 38 KB, 15,036 tokens) in the system prompt, each in a `<rule_doc>` tag, with `cache_control: ephemeral` on that block. A citation is valid when it names any existing section.

The H2 retrieval eval (`evals/results/h2_retrieval.md`) showed that retrieval is the weak point of RAG: the best variant has recall@5 of 65% and strict recall@1 of 22%. We needed to know whether skipping retrieval gives better answers, and at what cost.

`faredesk rag-vs-full` runs 20 fixed questions from `evals/rag_vs_full_set.jsonl` through both variants: 4 easy, 6 medium, 8 hard and 2 out of scope; 8 in Spanish and 12 in English. In the H2 retrieval eval, 6 of them were retrieval hits, 3 partial and 9 misses. Both runs below used `claude-sonnet-5-5` with effort `medium`.

### Run 1: full context failed on half of the questions

| Variant | Cites expected | Invalid citations | Total cost | p50 latency | answered / not_found / parse_error / refusal (in scope) |
|---|---:|---:|---:|---:|---|
| rag | 44% (8/18) | 0% (0/41) | $0.1472 | 4.4 s | 6 / 10 / 2 / 0 |
| full_context | 50% (9/18) | 0% (0/47) | $0.0828 | 3.8 s | 7 / 2 / 5 / 4 |

- **The headline rates were close, but they failed for different reasons.** RAG failed when retrieval missed: it cited the expected section 0 times on the 9 retrieval-miss questions. Full context failed when the call failed: 9 of its 18 in-scope calls ended in `parse_error` or `refusal`. On the 9 calls that did return an answer, full context cited the expected section every time.
- **The refusals were on harmless questions**, such as a grace-window refund, a missed flight, baggage or an airline schedule change.
- **The failures were deterministic.** An earlier partial run at effort `high` produced the same status for every call it reached.
- **The cause could not be seen.** `messages.parse` validates the JSON inside the SDK and raises `ValidationError` on a truncated answer, which loses the usage, `stop_reason`, `stop_details` and the raw text. For the same reason, the cost of those calls counted as $0.

### Changes between the runs

1. **Diagnostics.** `run_policy_call` uses `messages.create` with the same JSON schema in `output_config.format` and validates it in code with `RuleAnswer.model_validate_json`. A failed answer now keeps its usage, cost, `stop_reason`, the refusal category (`stop_details.category`) and its raw text. The eval also saves every answer to `evals/results/h2_rag_vs_full_answers.jsonl`.
2. **`RuleAnswer.reasoning` became `rules_applied`**, a note of one or two sentences naming the sections that apply. The model still reasons first with adaptive thinking.
   - The SDK defines the `reasoning_extraction` refusal category as a request that "asks the model to reproduce its internal reasoning in the response text". A field called `reasoning`, described as "worked out before answering", matches that description.
   - Both prompts were updated to ask for `rules_applied`.
3. **The `CitedSection` field descriptions became generic.** They had mentioned the `<rule>` tag of the RAG prompt, which does not exist in the full-context prompt.
4. **`MAX_TOKENS` rose from 8,000 to 16,000.**

### Run 2: after the changes

From `evals/results/h2_rag_vs_full.md`:

| Variant | Cites expected | Answered + cites expected | Invalid citations | Citations per answer | Out of scope not found | Total cost | p50 latency | Refusals / parse errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| rag | 50% (9/18) | 28% (5/18) | 0% (0/49) | 2.5 | 2/2 | $0.1534 | 3.0 s | 0 / 0 |
| full_context | 100% (18/18) | 89% (16/18) | 0% (0/99) | 5.0 | 2/2 | $0.1710 | 3.4 s | 0 / 0 |

Average tokens per request:

| Variant | Uncached input | Cache write | Cache read | Output |
|---|---:|---:|---:|---:|
| rag | 2,011 | 0 | 0 | 365 |
| full_context | 55 | 752 (one write of 15,036 on the first call) | 14,284 | 513 |

**Every one of the 40 calls ended with `end_turn`:** no refusals and no parse errors in either variant. The largest output was 878 tokens.

### What run 2 says

- **Full context is clearly better on quality.** It answered and cited the expected section on 16 of 18 in-scope questions, against 5 of 18 for RAG. It cited the expected section on all 9 retrieval-miss questions; RAG cited it on none of them and answered `not_found` on all 9. RAG also answered `not_found` on 4 questions where the expected section was among its chunks (ret-001, ret-013, ret-014, ret-020), so the 5 chunks are often not enough context to give a full answer even on a hit.
- **The two full-context `not_found` answers are correct behavior.**
  - ret-014 says refunds go back to the original payment method, citing the right sections, and notes that the documents do not cover the refund method for other refund types.
  - ret-041 cites `special_after_departure §4.2`: no amount is promised before an individual review, so no amount can be given.
  - In both, `found=false` reflects a partial answer, as the prompt asks.
- **The fix most likely came from removing the `reasoning` field, but this is not proven.** Run 2 changed four things at once and has no refusal to read a category from. The other changes are unlikely to explain it:
  - The largest output was 878 tokens, far below the old 8,000 limit, so `MAX_TOKENS` was not what failed.
  - Run 1 already failed the same way at effort `high` and `medium`.
  - Field descriptions do not trigger safety classifiers.
- **The cost is close, and depends on keeping the cache warm.** Over these 20 questions, full context cost 11% more ($0.1710 against $0.1534), because the first call paid a cache write of 15,036 tokens ($0.045 for that call).
  - Warm calls cost $0.0066 on average, against $0.0077 for RAG, about 14% less.
  - The cache write costs about $0.036 more than a cache read. At about $0.001 saved per warm call, full context breaks even after about 35 questions per cache write.
  - The cache lives 5 minutes from its last read, so steady traffic of at least one question every 5 minutes pays for the write once.
- **Output drives the cost of full context.** Output tokens are about 78% of a warm full-context call. Full context writes 513 output tokens against 365 for RAG, and cites 5.0 sections per answer against 2.5. Part of that is more complete answers. Part is over-citing: ret-028 cites 9 sections and ret-002 cites 7.
- **Over-citing also inflates "cites expected".** Citing more sections makes the expected one more likely to be among them. "Answered + cites expected" and the large gap on retrieval-miss questions still hold, but the eval does not yet measure citation precision.
- **Latency is similar.** The p50 is 3.0 s for RAG, including retrieval, against 3.4 s for full context, which writes longer answers.

### Limits of the evidence

- **The sample is small:** 18 in-scope questions, and one question is 5.6 percentage points. The 89% against 28% gap is large enough to hold, but the exact rates are not stable.
- **The eval only checks citations, not whether the answer text is right.** The answers read for this ADR (ret-002, ret-014, ret-041) were correct, but nothing grades them systematically.
- **One run.** The model is not deterministic; the RAG result moved from 6 to 5 answered with the expected citation between runs.

## Decision

1. **For the current corpus, policy questions use full context.** With 7 documents and about 15K tokens, the whole corpus fits in one cached prefix. Full context removes retrieval, the main source of RAG's misses, and in run 2 it answered with the expected citation on 16 of 18 questions against 5 of 18. Its cost is comparable to RAG: about 14% cheaper per warm request, and more expensive when traffic is too sparse to keep the cache warm.
2. **The answer schema does not ask the model to write out its reasoning.** `RuleAnswer` has `rules_applied`, not a chain-of-thought field. The model reasons with adaptive thinking, which is not part of the answer.
3. **RAG stays in the codebase as the path for a larger corpus.** If the corpus grows to thousands of documents, for example rules per country, it no longer fits.
   - 5,000 documents of the current size would be about 11 million tokens, over the 1M context window.
   - Even a corpus that fits would cost about $0.10 per request just to read from the cache.
   - RAG keeps input near 2K tokens whatever the corpus size.
   - At that scale, retrieval has to improve first. With today's retrieval, RAG answered with the expected citation on only 28% of the questions.
4. **The likely middle ground at scale is scoped full context:** filter by metadata such as country or fare family first, then send every document in that scope with cache control. Per-country corpora may well stay small enough for this.

## Alternatives considered

- **RAG only:** input stays near 2K tokens at any corpus size, but quality is bounded by retrieval. It cited the expected section on none of the 9 retrieval-miss questions, and it often answered `not_found` even on a hit. Rejected for the current corpus.
- **Full context with the Citations API** (document blocks with `citations.enabled`): gives citations tied to text spans, but it cannot be combined with structured outputs (400 error). Rejected; citations come from `cited_sections` and are checked in code.
- **Full context without caching:** about $0.03 of input per request, 4 times the input cost of RAG. Rejected.
- **Full context of the passenger's family document plus the `special_*` documents** (about 9K tokens): a smaller prefix, but one cache entry per family, and questions that compare families would lose context. Worth measuring if the corpus grows.
- **Server-side refusal fallback** (`fallbacks: "default"`): not needed once the refusals stopped. It would also mix answers from another model into the eval. Reconsider if refusals appear in production.

## Consequences

- **Positive:**
  - Much better answers on questions where retrieval misses.
  - No refusals or parse errors in run 2.
  - No database or embedding dependency on the answer path.
- **Positive:** failed answers are now diagnosable and billed correctly. Every answer keeps its usage, stop reason and refusal category, plus the raw text when it fails.
- **Negative:** the cost depends on keeping the cache warm. Low or bursty traffic pays a cache write of about $0.036 extra for each cold request. The 1-hour TTL costs 2x input to write and may be cheaper when questions arrive at least once an hour but not every 5 minutes.
- **Negative:** every request sends the whole corpus, so input grows linearly with it. A change to any document invalidates the cache for every request.
- **Negative:** full-context answers are longer and cite about twice as many sections. That costs output tokens and makes them slower for an agent to read.

## Follow-up

1. Add a citation precision metric to the eval (cited sections that are expected or also relevant, over all cited sections), so over-citing does not inflate "cites expected".
2. Reduce over-citing and length in the full-context prompt, for example "cite the sections the answer relies on, not every related one". Measure the effect on precision, output tokens and cost with `faredesk rag-vs-full --variant full_context`.
3. Grade answer correctness, not only citations, with labeled answers or an LLM judge.
4. Optional: confirm the cause of run 1's refusals by running the old `reasoning` field once against the new diagnostics and reading `stop_details.category`.
5. For RAG at scale: improve retrieval before relying on it (hybrid lexical and vector search, query rewriting, a larger `k`), and measure scoped full context.

Revisit this decision when the corpus no longer fits comfortably in a cached prefix (as a guide, above about 100K tokens), when rules per country arrive, or when real traffic is too sparse to keep the cache warm.
