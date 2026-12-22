# H2 answer eval: RAG vs full context

20 questions from evals/rag_vs_full_set.jsonl; model claude-sonnet-5-5, effort medium.

| Variant | Cites expected | Cites any relevant | Invalid citations | Out of scope not found | Avg input tokens | Avg cache read tokens | Total cost | p50 latency | Errors |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| rag | 44% (8/18) | 44% | 0% (0/41) | 2/2 | 1,998 | 0 | $0.1472 | 4.4 s | 0 |
| full_context | 50% (9/18) | 50% | 0% (0/47) | 2/2 | 15,082 | 15,028 | $0.0828 | 3.8 s | 0 |

Input token breakdown (averages over the answers that report usage):

| Variant | Uncached input | Cache write | Cache read | Output | p50 model latency |
|---|---:|---:|---:|---:|---:|
| rag | 1,998 | 0 | 0 | 418 | 4.4 s |
| full_context | 54 | 0 | 15,028 | 391 | 3.8 s |

Notes:

- Cites expected: in-scope answers whose cited_sections include expected_section. Cites any relevant also accepts an also_relevant section.
- Invalid citations: cited sections that fail the citation check, over all cited sections. For RAG a valid citation is a retrieved chunk; for full context, any section of the documents.
- Avg input tokens: uncached input plus cache writes plus cache reads, everything the model read per request.
- Total cost includes cache writes (1.25x input) and cache reads.
- p50 latency: retrieval plus the model call for RAG; the model call for full context.

## Per question

✓ cites the expected section (out of scope: found=false); ~ cites only an also_relevant section; ✗ neither.

| Case | Expected | Tags | rag | full_context |
|---|---|---|---|---|
| ret-002 | `fare_classic §3.2` | easy, es, retrieval_hit | answered ✓ | parse_error ✗ |
| ret-004 | `fare_classic §4.2` | easy, es, retrieval_hit | answered ✓ | not_found ✓ |
| ret-001 | `fare_basic §3.1` | easy, en, retrieval_partial | not_found ✓ | parse_error ✗ |
| ret-031 | `special_airline_changes §3` | easy, en, retrieval_miss | not_found ✗ | answered ✓ |
| ret-009 | `fare_basic §4.2` | medium, en, informal, retrieval_hit | answered ✓ | answered ✓ |
| ret-014 | `fare_basic §4.3` | medium, es, multi_document, retrieval_hit | parse_error ✗ | not_found ✓ |
| ret-017 | `fare_flex §2.3` | medium, en, retrieval_hit | answered ✓ | answered ✓ |
| ret-024 | `special_grace_window §3.1` | medium, en, paraphrase, retrieval_miss | not_found ✗ | refusal ✗ |
| ret-040 | `special_after_departure §2.2` | medium, en, retrieval_miss | not_found ✗ | answered ✓ |
| ret-041 | `special_after_departure §4.2` | medium, es, retrieval_miss | not_found ✗ | refusal ✗ |
| ret-011 | `fare_classic §4.2` | hard, en, boundary, retrieval_miss | not_found ✗ | answered ✓ |
| ret-012 | `fare_flex §4.2` | hard, es, boundary, retrieval_miss | not_found ✗ | parse_error ✗ |
| ret-013 | `fare_flex §4.2` | hard, en, multi_document, retrieval_partial | not_found ✓ | parse_error ✗ |
| ret-016 | `fare_classic §2.3` | hard, en, reasoning, retrieval_partial | answered ✓ | answered ✓ |
| ret-020 | `special_baggage §4.1` | hard, es, multi_hop, retrieval_hit | answered ✓ | refusal ✗ |
| ret-028 | `fare_classic §5.2` | hard, en, distractor, retrieval_miss | not_found ✗ | answered ✓ |
| ret-035 | `special_airline_changes §3.2` | hard, en, distractor, precedence, retrieval_miss | not_found ✗ | refusal ✗ |
| ret-043 | `special_airline_changes §5` | hard, es, precedence, retrieval_miss | parse_error ✗ | parse_error ✗ |
| ret-047 | none | out_of_scope, en | not_found ✓ | not_found ✓ |
| ret-048 | none | out_of_scope, es | not_found ✓ | not_found ✓ |
