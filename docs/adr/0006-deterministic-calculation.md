# ADR 0006: Money is calculated in code, not by the LLM

- **Status:** Accepted
- **Date:** 2026-12-28

## Context

`faredesk propose` drafts a resolution for a customer message. Many resolutions carry an amount: what to refund, or what to charge for a change. A support agent reviews the proposal before anything happens, but the amount is the part a reviewer is most likely to accept without recalculating it. A wrong amount means money lost, a customer overcharged, or a promise the airline has to honor or retract.

The rules behind the amounts (`docs/domain.md`) are closed and exact:

- an order of precedence, where the first rule that matches wins;
- thresholds on time: 24 hours since purchase, 24 and 168 hours to departure, 3 and 6 hours of schedule change;
- arithmetic on the booking: `taxes_amount + 0.50 × (ticket_price - taxes_amount)`, `75 + max(0, new_price - ticket_price)`, rounded half up to cents.

Nothing in them needs judgement. What does need judgement is reading the customer's message: what they ask for, what they claim, and whether the case must go to a person.

An LLM is a poor place for the first kind of work:

- **The output is not deterministic.** The same booking and message can give a different result between runs.
- **Arithmetic and boundaries are predicted, not executed.** A model that is usually right about "167 hours 59 minutes is less than 7 days" is not guaranteed to be.
- **It cannot be tested exhaustively.** An eval gives an error rate on a sample. A unit test on a pure function gives the same answer every time.
- **It can be pushed.** The customer's message is in the model's context, including any instruction written in it.
- **It is hard to audit.** An explanation written by the model does not prove how it got the number.

We have not measured how often the model gets these amounts wrong. This decision rests on the properties above, not on an observed error rate.

## Decision

**The model decides what is being asked. Code decides how much money it is.**

- `calculate_penalty` (`src/faredesk/policy/penalty.py`) is a pure function: no LLM, no I/O and no clock. The caller passes `now`.
- It applies the rules in the order of `docs/domain.md` section 3 and returns the decision, the amounts, the sections to cite and an explanation. Each result also records the rule ID that applied.
- Amounts are `Decimal`, never `float`, rounded to cents with `ROUND_HALF_UP`.
- The agent calls it through a tool. The model passes the PNR, the type of request and what the customer claims. The function reads the booking itself, so the model cannot alter the price, the taxes, the fare family or the dates.
- A claim that the booking does not show, such as an airline cancellation, is escalated instead of trusted.
- An escalated result carries no amount. `PenaltyResult` and `Proposal` both reject one.
- The system prompt and the tool description tell the model to copy the decision and the amounts, and never to calculate them.

## Alternatives considered

- **The model calculates from the rules** (full context or RAG, then structured output): no rule code to write, and a rule change is a document edit. Rejected: the schema guarantees that the amount is a number, not that it is the right number.
- **The model calculates and code verifies:** verifying needs the same rule implementation, so the model's calculation adds cost and a source of disagreement without adding safety.
- **The model writes and runs the calculation** (code execution): the arithmetic would be exact, but the model would still choose the formula and the thresholds on every request. Rejected.
- **No LLM at all:** the rules need structured input, and customers write free text in Spanish and English. The model is how the message becomes that input.

## Consequences

- **Positive:**
  - The same input always gives the same amount.
  - The rules are covered by unit tests, including the boundaries (`tests/test_penalty.py`), with no API key and no cost.
  - Each amount traces back to a rule ID and to sections of the conditions of carriage.
- **Negative:**
  - The rules now live in three places: `docs/domain.md`, the customer documents in `data/fare_rules/` and the code. A rule change must update all of them, and nothing checks that they agree.
  - A new kind of charge needs new code and tests before the agent can handle it reliably.
  - The amount is only as good as the input. A model that misreads the request type, misses a medical reason or passes a wrong `new_price` gets an exact answer to the wrong question.

## Current gaps

The decision is not yet fully enforced:

1. **Nothing checks the submitted amounts.** `submit_proposal` validates the shape of the `Proposal`, not that `refund_amount` and `change_fee` match what `calculate_penalty` returned. Copying them depends on the model following the prompt.
2. **Baggage charges are calculated by the model.** `calculate_penalty` does not cover R15 to R18. The model reads the price from the rules, puts the charge in `change_fee` and, with several bags or a change in the same message, adds the amounts itself.
3. **`new_price` comes from the model.** The only source in the agent's context is the customer's message, so a price the customer states can set the fare difference. The reviewer has to verify it.

## Follow-up

1. In the agent loop, keep the results of `calculate_penalty` and reject a proposal whose amounts differ from them.
2. Add a deterministic baggage calculation as a tool, including the total when a case has several charges.
3. Take `new_price` from a fare lookup, or mark it as unverified in the proposal.

Revisit this decision only if the rules start to need judgement that cannot be written as code. Even then, that judgement should lead to an escalation, not to an amount chosen by the model.
