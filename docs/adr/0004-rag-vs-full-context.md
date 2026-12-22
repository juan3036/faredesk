# ADR 0004: Answer policy questions with full context for the current corpus, keep RAG for scale

- **Status:** Accepted
- **Date:** 2026-12-22

## Context

`faredesk` answers support agents' questions about fare rules with citations to numbered sections. There are two implementations that share the `RuleAnswer` schema and the same citation check:

- **RAG** (`answer_policy_question`): retrieves the 5 closest section chunks from pgvector (family filter) and sends them in the user message. A citation is valid when it names a retrieved chunk.
- **Full context** (`answer_full_context`): puts all 7 documents of `data/fare_rules/` (about 38 KB, 15,028 tokens) in the system prompt, each in a `<rule_doc>` tag, with `cache_control: ephemeral` on that block. A citation is valid when it names any existing section.

The H2 retrieval eval (`evals/results/h2_retrieval.md`) showed that retrieval is the weak point of RAG: the best variant has recall@5 of 65% and strict recall@1 of 22%. We needed to know whether skipping retrieval altogether gives better answers, and at what cost.

`faredesk rag-vs-full` ran 20 fixed questions from `evals/rag_vs_full_set.jsonl` (4 easy, 6 medium, 8 hard, 2 out of scope; 8 Spanish, 12 English; 6 retrieval hits, 3 partial, 9 misses in the H2 retrieval eval) through both variants with `claude-sonnet-5-5`, effort `medium`. Results from `evals/results/h2_rag_vs_full.md`:

| Variant | Cites expected | Invalid citations | Out of scope not found | Avg input tokens | Avg cache read | Total cost | p50 latency |
|---|---:|---:|---:|---:|---:|---:|---:|
| rag | 44% (8/18) | 0% (0/41) | 2/2 | 1,998 | 0 | $0.1472 | 4.4 s |
| full_context | 50% (9/18) | 0% (0/47) | 2/2 | 15,082 | 15,028 | $0.0828 | 3.8 s |

Status of the 18 in-scope answers:

| Variant | answered | not_found | parse_error | refusal |
|---|---:|---:|---:|---:|
| rag | 6 | 10 | 2 (ret-014, ret-043) | 0 |
| full_context | 7 | 2 | 5 (ret-002, ret-001, ret-012, ret-013, ret-043) | 4 (ret-024, ret-041, ret-020, ret-035) |

### What the numbers say

- **The headline rates are close, but they fail for different reasons.** RAG fails when retrieval misses: on the 9 retrieval-miss questions it cited the expected section 0 times, and on the 9 hit or partial questions it did so 8 times. Full context fails when the call fails: 9 of its 18 in-scope calls ended in `parse_error` or `refusal`. **On the 9 calls that did return an answer, full context cited the expected section 9 times**, including the 4 retrieval-miss questions it answered (ret-031, ret-040, ret-011, ret-028). RAG's ceiling is retrieval recall; full context's ceiling is its error rate, which is a defect we can fix.
- **No invalid citations in either variant.** Both check citations in code against the allowed sections.
- **"Cites expected" does not require `found=true`.** RAG ret-001 and ret-013 and full context ret-004 and ret-014 cite the expected section but return `not_found`. Counting only `answered` with the expected citation: RAG 6/18, full context 7/18.
- **Full context is cheaper per request while the cache is warm.** Uncached input averages 54 tokens; the 15,028 document tokens are read from cache at $0.10 per million (0.05x input) instead of $2.00. Per request with usage: RAG $0.0082 (18 requests), full context $0.0055 (15 requests).
- **Full context is slightly faster:** p50 3.8 s against 4.4 s, which for RAG includes embedding and the database query.

### Caveats on the numbers

- **Total cost is undercounted for parse errors.** The SDK raises `ValidationError` before it returns `usage`, so the 5 full-context parse errors and 2 RAG parse errors were billed but count $0. The per-request figures above divide only by the requests that report usage.
- **This run had no cache write.** The cache was still warm from an earlier run, so the report has 0 cache-write tokens. A cold start writes the 15,028 tokens once at 1.25x input, about $0.038, and the cache lasts 5 minutes from the last read. With fewer than one question every 5 minutes, every request pays that write and full context costs about $0.04 per request, roughly 5 times RAG.
- **The sample is small.** 18 in-scope questions; one question is 5.6 percentage points. The 44% against 50% gap is not significant by itself.
- **The failures are deterministic, not noise.** An earlier partial run at effort `high` (16 of 40 calls, report not saved) produced exactly the same status for every call it reached, including the parse errors on ret-002 and ret-001, the `not_found` on ret-004 and the refusal on ret-024. Lowering effort from `high` to `medium` changed nothing.

### Likely causes of the full-context errors

We cannot confirm the cause yet: `messages.parse` raises `ValidationError` inside the SDK, and the response with its `stop_reason`, `stop_details` and raw text is lost. In order of likelihood:

1. **A refusal or a truncation cut the JSON short.** `RuleAnswer` and `CitedSection` have no constraints beyond types, and structured outputs constrain decoding to the schema, so a complete response cannot fail validation. A response that stops early can: either `stop_reason: "refusal"` partway through the output, or `stop_reason: "max_tokens"`. In both cases `parse` tries to validate partial JSON and raises, so our `refusal` branch in `PolicyCall.from_response` never runs. Each log line reported exactly 1 validation error, which matches a single invalid-JSON error.
2. **The safety classifiers are active on these prompts.** Full context had 4 explicit refusals on harmless questions (a grace-window refund, a missed flight, baggage, an airline schedule change). Some parse errors are probably refusals that started after some output. Sonnet 5.5 refuses in five `stop_details` categories (`cyber`, `bio`, `frontier_llm`, `reasoning_extraction`, `general_harms`). One hypothesis to test: the `reasoning` field asks the model to write its reasoning into the output, which may look like reasoning extraction, and the longer full-context prompt may make that more likely. RAG has the same field and no refusals, so this is unconfirmed.
3. **Truncation at `MAX_TOKENS = 8_000` is less likely.** Average output is about 400 tokens, and lowering effort did not change the failures. It is not ruled out, because the failed calls are not in that average.
4. **Prompt and schema mismatch.** The `CitedSection` field descriptions mention a `<rule>` tag with a `section` attribute, which exists in the RAG prompt but not in the full-context prompt (`<rule_doc>`, sections are headings). This is unlikely to cause parse errors, but the schema should describe what the model sees.
5. **The two suspicious `not_found` answers (ret-004, easy; ret-014)** cite the expected section, so the model found the rule but judged it incomplete. The eval does not save `reasoning`, so we cannot tell why.

## Decision

1. **For the current corpus, policy questions use full context.** With 7 documents and about 15K tokens, the whole corpus fits in a cached prefix. Full context removes the retrieval step, which is the main source of RAG's misses, and costs less per request while the cache is warm. It is chosen on the condition that the parse errors and refusals are fixed first (see Follow-up); until then the RAG path stays available.
2. **RAG stays in the codebase and is the path for a larger corpus.** If the corpus grows to thousands of documents, for example rules per country, it no longer fits: 5,000 documents of the current size would be about 11 million tokens, over the 1M context window, and even a corpus that fits would cost about $0.10 per request just to read from cache. RAG keeps input near 2K tokens whatever the corpus size, so at that scale it is the only viable option. The expected-citation rates of the two variants are close enough that RAG is acceptable at scale once retrieval improves.
3. **The likely middle ground at scale is scoped full context:** filter by metadata (country, fare family) first, then send every document in that scope with cache control. Per-country corpora may well stay small enough for this.

## Alternatives considered

- **RAG only:** cheapest at any scale, but bounded by retrieval recall (recall@5 65%), and it cited the expected section on none of the 9 retrieval-miss questions. Rejected for the current corpus.
- **Full context with the Citations API** (document blocks with `citations.enabled`): gives citations tied to text spans, but it is incompatible with structured outputs (400 error). Rejected; citations come from `cited_sections` and are checked in code.
- **Full context without caching:** about $0.03 of input per request, 4 times RAG. Rejected.
- **Full context of the passenger's family document plus the `special_*` documents** (about 9K tokens): a smaller prefix, but each family has its own cache prefix, and questions that compare families would lose context. Worth measuring if the corpus grows.

## Consequences

- **Positive:** better answers on questions where retrieval misses, a cheaper request at steady traffic, slightly lower latency, and no database or embedding dependency on the answer path.
- **Negative:** the cost depends on keeping the cache warm. Low or bursty traffic pays a cache write of about $0.038 for each cold request. The 1-hour TTL costs 2x input to write and may be cheaper when there is a question at least once an hour.
- **Negative:** every request sends the whole corpus, so input grows linearly with the corpus. A change to any document invalidates the cache for all requests.
- **Risk:** the error rate (9 of 18 in-scope calls) is unacceptable in production until it is diagnosed.

## Follow-up

Diagnose the errors first, then re-run the same 20 questions:

1. Replace `messages.parse` with `messages.create` using the same JSON schema in `output_config.format`, and validate with `RuleAnswer.model_validate_json`. A failed validation then keeps `usage`, `stop_reason`, `stop_details` and the raw text, and its cost is counted.
2. Store `stop_reason` and `stop_details.category` in `PolicyAnswer`, and show them in the progress log and the per-question table.
3. Save every answer (`reasoning`, `answer`, `cited_sections`, status) to a JSONL next to the report, to read cases like ret-004 and ret-014.
4. According to what the stop reasons show:
   - `refusal`: test renaming or removing the `reasoning` field, and consider the server-side fallback (`fallbacks: "default"`, beta `server-side-fallback-2026-07-01`). Report fallback answers separately, since they come from another model.
   - `max_tokens`: raise `MAX_TOKENS` or lower effort for this route.
5. Make the `CitedSection` field descriptions match each prompt, or make them generic.
6. Add an "answered and cites expected" metric and a cold-cache measurement to the report.
7. For RAG at scale: improve retrieval before relying on it (hybrid lexical and vector search, query rewriting, a larger `k`), and measure scoped full context.

Revisit this decision when the corpus no longer fits comfortably in a cached prefix (as a guide, above about 100K tokens), when rules per country arrive, or when real traffic is too sparse to keep the cache warm.
