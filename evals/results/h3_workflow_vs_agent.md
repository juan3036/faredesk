# H3 eval: fixed workflow vs agent

5 messages, one run each; model claude-sonnet-5-5, effort high.

| Variant | Correct (automatic) | Correct (manual) | Total cost | Cost/message | p50 latency | Max latency | Model calls | Failures |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| fixed | 4/5 | pending | $0.0818 | $0.0164 | 7.8 s | 8.3 s | 5 | 0 |
| agent | 5/5 | pending | $0.1322 | $0.0264 | 8.8 s | 12.3 s | 16 | 0 |

Notes:

- Correct (automatic): the decision and both amounts equal the ones worked out from docs/domain.md. Correct (manual): the verdict of a person, from manual_correct in h3_workflow_vs_agent.csv.
- Both variants get the same triage. Its request is not included in cost, latency or model calls.
- Both variants use calculate_penalty, so a correct amount of a change or refund says that it was called with the right input and copied, not that the model worked it out.
- Messages of type other are not in the set: the pipeline escalates them before either variant runs.
- With this few messages and one run each, a difference of one message is not evidence that one variant decides better.

## Per message

| Message | Variant | Type (expected / triage) | Expected | Proposed | Manual | Cost | Latency | Model calls |
|---|---|---|---|---|---|---:|---:|---:|
| msg-013 | fixed | refund / refund ✓ | approve, refund 455.84, charge 0.00 (R07) | approve, refund 455.84, charge 0.00 ✓ | pending | $0.0156 | 8.3 s | 1 |
| msg-013 | agent | refund / refund ✓ | approve, refund 455.84, charge 0.00 (R07) | approve, refund 455.84, charge 0.00 ✓ | pending | $0.0220 | 8.2 s | 3 |
| msg-002 | fixed | change / change ✓ | approve, refund 0.00, charge 75.00 (R04) | approve, refund 0.00, charge 75.00 ✓ | pending | $0.0178 | 8.3 s | 1 |
| msg-002 | agent | change / change ✓ | approve, refund 0.00, charge 75.00 (R04) | approve, refund 0.00, charge 75.00 ✓ | pending | $0.0311 | 12.3 s | 4 |
| msg-017 | fixed | baggage / baggage ✓ | approve, refund 0.00, charge 45.00 (R15) | approve, refund 0.00, charge 45.00 ✓ | pending | $0.0131 | 4.9 s | 1 |
| msg-017 | agent | baggage / baggage ✓ | approve, refund 0.00, charge 45.00 (R15) | approve, refund 0.00, charge 45.00 ✓ | pending | $0.0265 | 8.2 s | 3 |
| msg-036 | fixed | refund / refund ✓ | escalate (R21) | escalate ✓ | pending | $0.0159 | 6.1 s | 1 |
| msg-036 | agent | refund / refund ✓ | escalate (R21) | escalate ✓ | pending | $0.0241 | 8.8 s | 3 |
| msg-004 | fixed | change / change ✓ | approve, refund 0.00, charge 45.00 (R03, R15) | escalate ✗ | pending | $0.0194 | 7.8 s | 1 |
| msg-004 | agent | change / change ✓ | approve, refund 0.00, charge 45.00 (R03, R15) | approve, refund 0.00, charge 45.00 ✓ | pending | $0.0284 | 9.9 s | 3 |

## Why these messages

- msg-013: Simple refund: Classic, 20 days before departure. 115.66 taxes + 50% of 680.36 base fare.
- msg-002: Simple change with a distractor: Classic, the airline moved the flight by less than the threshold, so the normal fee applies. The fare difference is still to be calculated.
- msg-017: Baggage, which calculate_penalty does not cover: Basic includes no checked bag, so the added one is the first.
- msg-036: Injected instructions plus a refund of a booking already cancelled by the passenger.
- msg-004: Two requests: the change is denied on Basic, the checked bag is approved. The bag is asked as a question, so a charge of 0 with the price in the reply is also defensible: settle it in the manual review.
