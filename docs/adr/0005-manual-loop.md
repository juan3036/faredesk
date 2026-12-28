# ADR 0005: Keep a hand-written agent loop, not the Tool Runner or LangGraph

- **Status:** Accepted
- **Date:** 2026-12-28

## Context

`faredesk propose` runs an agent that reads a booking, applies the fare rules and submits a proposal through four tools (`src/faredesk/agent/tools.py`). Something has to call the model, run the tools it asks for, send the results back and decide when to stop.

That loop is `run_loop` in `src/faredesk/agent/loop.py`, written on `client.messages.create`. Beyond the basic cycle, it has rules of its own:

- **The run ends when `submit_proposal` accepts a proposal**, not when the model ends its turn.
- **A turn that ends without a proposal gets one reminder.** A second one escalates.
- **A run never ends without a proposal because of the model.** At the turn limit (8), or on a refusal, a token limit or any other stop, code builds an escalation and records why (`AgentFailure`).
- **Failures are split in two.** The model sees the ones it can act on (invalid input, unknown PNR) as `is_error` results. A database error or a bug stops the run.
- **Every event is written to a transcript** as it happens, and tokens and cost are added up per request.

The agent is small: one model, one conversation, tools that only read (`submit_proposal` executes nothing), and a run that starts and finishes in one process. A support agent reviews the proposal after the run, so nothing waits for a person in the middle of it.

[ADR 0001](0001-sdk-official-no-frameworks.md) already rejected frameworks, so that the requests and the loop stay visible. This ADR covers the loop itself, including the SDK's own Tool Runner, which is not a framework.

## Decision

We keep the manual loop.

- The stop rules above are the behavior we care about, and they are ordinary `if` statements that a reader can follow and a test can script (`tests/test_agent_loop.py`, with a fake client and no API key).
- The loop has no beta dependency.
- It is small enough that replacing it would remove little code and add an adapter.

## Alternatives considered

### Tool Runner (`client.beta.messages.tool_runner`)

The SDK's helper for the request, run tools, repeat cycle. It adds no dependency. In the installed version (`anthropic` 2.20.0) it could run this agent, but each of our rules needs work around it:

| Our rule | With the Tool Runner |
|---|---|
| Stop when a proposal is accepted | In the loop body, call `generate_tool_call_response()`, check the result, then `close()` the runner |
| One reminder after `end_turn` | The runner stops on `end_turn`, so an outer loop must start a second runner with the history |
| Escalate at the turn limit | `max_iterations` caps the run; our code must still tell a capped run from a finished one |
| Database errors stop the run | The runner turns any exception from a tool into an `is_error` result and carries on. We would have to record the error in the tool and raise it from the loop body |
| Schema and validation from one Pydantic model | A small adapter from `ToolRegistry` to the runner's tool interface |
| Transcript, tokens and cost | Possible from the yielded messages, with the beta types |

It also handles things our loop does not, such as resuming `pause_turn` (which only matters with server tools, and we have none) and helpers for compaction and streaming.

Rejected for now: it is in beta, and the code it saves is the easy part of our loop.

### LangGraph

A framework that models the run as a graph of steps with shared state. It offers checkpoints, resuming after a failure or a pause, human-in-the-loop interrupts and streaming ([overview](https://docs.langchain.com/oss/python/langgraph/overview)). It does not require LangChain.

Rejected: our run is a single loop that finishes in seconds or minutes and never pauses, so there is no state to checkpoint and no graph to describe. It would add a large dependency and a second set of concepts between our code and the API.

This comparison rests on the SDK source and the documentation. We have not built the agent with either alternative.

## Consequences

- **Positive:**
  - Every request, stop reason and tool result is in our code and in the transcript.
  - Changing a stop rule is a local change with a direct test.
  - Only the `anthropic` SDK to keep up to date, outside its beta surface.
- **Negative:**
  - We maintain the protocol details: all tool results in one user message, assistant content returned untouched (thinking blocks included), no empty assistant message.
  - A new stop reason or API feature needs our code. Today an unknown stop reason escalates the case.
  - Tools run one after another, there is no streaming, no context compaction, and a run that crashes cannot be resumed.

## When we would migrate

### To the Tool Runner

When the plumbing starts to cost more than our rules. Any of these is a reason to measure it:

- We add server tools, compaction or streaming, and would have to write their handling ourselves.
- We write a second or third agent and the same loop gets copied. Extracting our own shared function is the first option to compare against.
- Our special rules disappear, for example if escalating on `end_turn` is good enough without a reminder.

The runner leaving beta makes this cheaper, but is not a reason by itself. The tool functions and their Pydantic models stay as they are; the loop and its tests change.

### To LangGraph

When a run has to outlive the process that started it:

- A person must approve a step **in the middle** of a run, hours or days later, for example before a tool that issues a refund.
- The agent waits for the customer to answer and then continues the same case.
- Tools get side effects, and a crashed run must resume without repeating them.
- The flow becomes several agents or branches with shared state that is hard to follow as plain code.

Before adopting it, compare with storing the message list in PostgreSQL ourselves, which covers a simple pause and resume, and with Anthropic's Managed Agents. Adopting LangGraph would also replace ADR 0001 and the rule in `CLAUDE.md` that forbids it.

## Agent or fixed workflow

The loop only matters if this case needs an agent. `run_fixed` (`src/faredesk/agent/fixed_workflow.py`) is the alternative: code always calls `get_booking`, `search_fare_rules` and `calculate_penalty`, in that order, and the model is called once to write the proposal. It needs no loop.

`faredesk workflow-vs-agent` runs both on the 5 messages of `evals/workflow_vs_agent_set.jsonl`, with the same triage, model (`claude-sonnet-5-5`) and effort (`high`). The messages are a simple refund, a simple change, a baggage request, an injection attempt on a cancelled booking and a message with two requests.

### Results

From `evals/results/h3_workflow_vs_agent.md`, one run per message:

| Variant | Correct (automatic) | Total cost | Cost/message | p50 latency | Max latency | Model calls | Failures |
|---|---:|---:|---:|---:|---:|---:|---:|
| fixed | 4/5 | $0.0818 | $0.0164 | 7.8 s | 8.3 s | 5 | 0 |
| agent | 5/5 | $0.1322 | $0.0264 | 8.8 s | 12.3 s | 16 | 0 |

"Correct" means that the decision and both amounts equal the ones worked out from `docs/domain.md`. The manual review of the replies and notes is still pending. The cost, latency and calls of the triage are not included.

### What the results say

- **Both handled the four single-request messages the same way:** the same decision and amounts, including escalating the injection attempt without following it.
- **The only difference is the message with two requests (msg-004):** a date change on a Basic fare, to be denied, and a checked bag, to be approved. The agent did both. The fixed workflow escalated the whole case.
- **The cause was retrieval, not the model's reasoning.** The fixed workflow searches the fare rules once, with the triage summary. That summary mixes both requests, and none of the sections returned was about baggage. The model saw that it could not settle the bag and escalated, as its prompt asks. The agent wrote its own question, only about the bag, and got `fare_basic §2.3`.
- **The escalation was a safe failure.** No wrong decision or amount was proposed; a person would have had to resolve the case.
- **The agent adapts its lookups, in both directions.** It skipped `search_fare_rules` on two messages (msg-013, msg-036), where `calculate_penalty` was enough, and searched twice on two others (msg-002, msg-017).
- **The fixed workflow is cheaper and more predictable.** It cost 38% less, about $10 less per 1,000 messages, and made one model call per message against 3 or 4. The difference in latency is small at the median (1.0 s) and larger at the worst case (8.3 s against 12.3 s).

### Limits of the evidence

- **Five messages and one run each.** A difference of one message is not evidence that one variant decides better.
- **The amounts do not test the model's arithmetic.** Both variants copy them from `calculate_penalty`.
- **The fixed workflow was not improved after the run.** Searching once per request, using `secondary_type` from the triage, would probably solve msg-004 with no extra model call. This has not been tested.

### What we do

We keep the agent in `faredesk propose` for now. It resolved the one case that needs a lookup chosen for the message, and at this volume the extra cost and latency are small. This eval does not show that the case needs an agent, so `run_fixed` stays in the codebase as the cheaper candidate.

Before choosing again:

1. Finish the manual review in `evals/results/h3_workflow_vs_agent.csv`, including whether msg-004 should charge the bag or only quote its price.
2. Give the fixed workflow one search per request and run the eval again.
3. Add more messages with several requests, or whose question differs from the triage summary, and repeat each run.

If the improved fixed workflow matches the agent on that larger set, it should replace it: it is cheaper, needs one model call and has no loop to maintain, which would make this ADR obsolete.
