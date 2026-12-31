# ADR 0007: Expose booking lookups and fare rules over MCP, keep decisions in the agent

- **Status:** Accepted for local development with the sample data
- **Date:** 2026-12-31

## Context

`andes-bookings` (`mcp_server/server.py`) is an MCP server with two kinds of client: the agent of `faredesk propose`, and general clients such as Claude Code or the MCP Inspector.

The agent has four tools. Before the server existed, all of them ran in its own process. We had to choose which capabilities move to the server, knowing that:

- **Every client sees everything the server publishes.** The server does not identify its callers, so it cannot offer a tool to one client and hide it from another.
- **A general client does not follow our process.** It has no triage, no agent prompt, no stop rules and no guarantee that a person reviews the result.
- **The model may be reading untrusted text**, such as a customer's message, when it calls a tool.

## Decision

**The server exposes facts to read. Decisions, and the steps of our own process, stay in the agent.**

A capability goes on the server only if it meets all three conditions:

1. It only reads.
2. It is useful to a client that knows nothing about the FareDesk process.
3. Its result is correct without the instructions in our prompts.

### What is exposed

| Kind | Name | Why | Limits |
|---|---|---|---|
| Tool | `get_booking(pnr)` | The basic fact of every case; the agent needs it too | One booking per call, email masked |
| Tool | `list_bookings_by_email(email)` | Finds the PNR when the client only has the email | Exact match; at most 50 results, with only PNR, route, departure and status |
| Resource | `fare-rules://{doc_id}` | The published conditions of carriage, with no personal data | Only the documents in `data/fare_rules/` |

The fare rules are a resource because they are fixed documents with a known name: the client chooses which one to load. The bookings are tools because the model needs to look them up with a value from the conversation.

The agent uses only `get_booking`. `MCP_TOOLS` in `src/faredesk/agent/wiring.py` is an allowlist, so a tool added to the server does not reach the agent's model by itself. `calculate_penalty` reads the booking through the same MCP tool.

### What is not exposed

| Capability | Where it lives | Why not |
|---|---|---|
| `calculate_penalty` | Agent process | Fails condition 3. It does not check that the sender matches the booking, nor detect cases such as a death or legal action. The agent's prompt covers those; another client could take its `approve` as final |
| `search_fare_rules` | Agent process | Fails condition 3. It always returns the closest sections, even when none answers the question, and recall@5 is 65% ([ADR 0004](0004-rag-vs-full-context.md)). It would also give the server the embedding model and access to another table. The resource gives the complete text instead |
| `submit_proposal` | Agent process | Fails condition 2. It executes nothing: it is the signal that ends the agent loop ([ADR 0005](0005-manual-loop.md)) |
| Change, cancel or refund a booking | Nowhere | Fails condition 1. FareDesk only proposes, and a support agent reviews. Without authentication, any client could move money |
| Free SQL, or listing and filtering all bookings | Nowhere | It would allow copying the whole table in a few calls |
| Full email address | Database only | No client needs it to identify a booking, and what a tool returns enters the model's context |

### How the limit is enforced

The limit does not depend on the tool descriptions:

- **Database role:** the server connects as `faredesk_readonly`, which can only `SELECT` from `bookings`. A bug in the server cannot modify a booking.
- **Output models:** `BookingDetails` has no field for the full email.
- **Credentials:** `McpSettings` declares only `MCP_DATABASE_URL`. When the agent launches the server over stdio, the subprocess does not receive the API key or `DATABASE_URL` in its environment.

`read_only_hint` is also set, but it is information for the client, not a control.

## Alternatives considered

- **Put all four tools on the server.** One place for every tool, and other clients could work out a penalty. Rejected for the reasons in the table above.
- **Expose only `get_booking`.** The smallest surface, and enough for the agent. Rejected because a general client often has the email and not the PNR, and the rules carry no risk. This is the option to return to if the email search is not used, because it is the most sensitive tool.
- **No MCP server, only local functions.** Simpler and faster for the agent, which gains no new capability from MCP. Rejected because other clients could not read the bookings, and because the server gives the agent's booking reads a role that cannot write.

## Consequences

- **Positive:**
  - A client can read a booking, but cannot use the server to change one.
  - The agent and the other clients read bookings through the same code, with the same masking.
  - The rules on money keep one entry point, inside the process that knows when to escalate.
- **Negative:**
  - The agent depends on another process. If the server fails, the run stops.
  - The agent sees only the masked email, so it cannot fully check a sender who gives only an email address.
  - The agent's tools live in two places, with two ways of defining and validating them.
  - A general client that reads the rules can still work out an amount by itself, which [ADR 0006](0006-deterministic-calculation.md) forbids for the agent. The server cannot prevent it.

## Current gaps

Read-only does not mean safe to publish. From the [security review](../security/mcp.md):

1. **HTTP has no authentication (H1).** Whoever reaches the server can read any booking whose PNR or email they know or guess.
2. **There is no authorization per booking or per tool (H2).** An email is enough to get all the PNRs of a person. The agent's allowlist does not protect the server, because it is in the client.

Until both are fixed, the server is only for localhost and fictional data.

## When we would revisit this

- **Real bookings or access beyond localhost:** fix H1 and H2 first, and decide again whether `list_bookings_by_email` is published by default.
- **Another client needs penalties:** expose `calculate_penalty` only if its result says what it did not check, so that condition 3 holds.
- **Fare rules too large to load as documents:** reconsider a search tool, once its recall is good enough.
- **Write operations:** they need a new ADR covering at least caller identity, human approval of each operation, idempotency and an audit log. They should go on a separate server with its own database role.
