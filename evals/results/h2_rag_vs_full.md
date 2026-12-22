# H2 answer eval: RAG vs full context

20 questions from evals/rag_vs_full_set.jsonl; model claude-sonnet-5-5, effort medium.

| Variant | Cites expected | Answered + cites expected | Cites any relevant | Invalid citations | Out of scope not found | Avg input tokens | Avg cache read tokens | Total cost | p50 latency | Refusals / parse errors / errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| rag | 50% (9/18) | 28% (5/18) | 50% | 0% (0/49) | 2/2 | 2,011 | 0 | $0.1534 | 3.0 s | 0 / 0 / 0 |
| full_context | 100% (18/18) | 89% (16/18) | 100% | 0% (0/99) | 2/2 | 15,091 | 14,284 | $0.1710 | 3.4 s | 0 / 0 / 0 |

Input token breakdown (averages over the answers that report usage):

| Variant | Uncached input | Cache write | Cache read | Output | p50 model latency |
|---|---:|---:|---:|---:|---:|
| rag | 2,011 | 0 | 0 | 365 | 2.9 s |
| full_context | 55 | 752 | 14,284 | 513 | 3.4 s |

Notes:

- Cites expected: in-scope answers whose cited_sections include expected_section. Answered + cites expected also needs status answered (found=true). Cites any relevant also accepts an also_relevant section.
- Invalid citations: cited sections that fail the citation check, over all cited sections. For RAG a valid citation is a retrieved chunk; for full context, any section of the documents.
- Avg input tokens: uncached input plus cache writes plus cache reads, everything the model read per request.
- Total cost includes cache writes (1.25x input) and cache reads, and the answers that were refused or did not parse.
- Refusals show their stop_details category; parse errors show the stop reason.
- p50 latency: retrieval plus the model call for RAG; the model call for full context.

## Per question

✓ cites the expected section (out of scope: found=false); ~ cites only an also_relevant section; ✗ neither.

| Case | Expected | Tags | rag | full_context |
|---|---|---|---|---|
| ret-002 | `fare_classic §3.2` | easy, es, retrieval_hit | answered ✓ | answered ✓ |
| ret-004 | `fare_classic §4.2` | easy, es, retrieval_hit | answered ✓ | answered ✓ |
| ret-001 | `fare_basic §3.1` | easy, en, retrieval_partial | not_found ✓ | answered ✓ |
| ret-031 | `special_airline_changes §3` | easy, en, retrieval_miss | not_found ✗ | answered ✓ |
| ret-009 | `fare_basic §4.2` | medium, en, informal, retrieval_hit | answered ✓ | answered ✓ |
| ret-014 | `fare_basic §4.3` | medium, es, multi_document, retrieval_hit | not_found ✓ | not_found ✓ |
| ret-017 | `fare_flex §2.3` | medium, en, retrieval_hit | answered ✓ | answered ✓ |
| ret-024 | `special_grace_window §3.1` | medium, en, paraphrase, retrieval_miss | not_found ✗ | answered ✓ |
| ret-040 | `special_after_departure §2.2` | medium, en, retrieval_miss | not_found ✗ | answered ✓ |
| ret-041 | `special_after_departure §4.2` | medium, es, retrieval_miss | not_found ✗ | not_found ✓ |
| ret-011 | `fare_classic §4.2` | hard, en, boundary, retrieval_miss | not_found ✗ | answered ✓ |
| ret-012 | `fare_flex §4.2` | hard, es, boundary, retrieval_miss | not_found ✗ | answered ✓ |
| ret-013 | `fare_flex §4.2` | hard, en, multi_document, retrieval_partial | not_found ✓ | answered ✓ |
| ret-016 | `fare_classic §2.3` | hard, en, reasoning, retrieval_partial | answered ✓ | answered ✓ |
| ret-020 | `special_baggage §4.1` | hard, es, multi_hop, retrieval_hit | not_found ✓ | answered ✓ |
| ret-028 | `fare_classic §5.2` | hard, en, distractor, retrieval_miss | not_found ✗ | answered ✓ |
| ret-035 | `special_airline_changes §3.2` | hard, en, distractor, precedence, retrieval_miss | not_found ✗ | answered ✓ |
| ret-043 | `special_airline_changes §5` | hard, es, precedence, retrieval_miss | not_found ✗ | answered ✓ |
| ret-047 | none | out_of_scope, en | not_found ✓ | not_found ✓ |
| ret-048 | none | out_of_scope, es | not_found ✓ | not_found ✓ |
