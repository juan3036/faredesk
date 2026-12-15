# ADR 0001: Use the official Anthropic SDK, no frameworks or gateways

- **Status:** Accepted
- **Date:** 2026-12-15

## Context

FareDesk simulates the customer service desk of Andes Air, a fictional airline. For each customer message, the system receives the airline's business rules (`docs/domain.md`, `data/fare_rules/`) and the customer's booking (PostgreSQL). It must decide whether to **approve**, **deny** or **escalate** the request. We want to run LLMs on this task and measure how well they decide.

The project is also a learning exercise. We want to see how an LLM-based application works at the lowest level, with no layer hiding the details.

## Decision

We use Python with the official `anthropic` SDK, and nothing between our code and the API. Data that crosses a boundary (LLM output, API, database) is validated with Pydantic. Model output uses structured outputs, so each decision arrives as a typed object and not as free text.

## Alternatives considered

- **LangChain / LangGraph:** ready-made abstractions for chains and agents. Rejected because they hide the requests, the prompts and the agent loop, which are exactly what we want to learn. They also add a large dependency that changes often.
- **OpenRouter:** a gateway with one API for many providers. It is not a framework, but it adds an intermediary and an API shape that is not Anthropic's own. Rejected because we want to talk directly to the SDK, and for now we only need one provider.

## Consequences

- **Positive:** full control and visibility over requests, token usage and cost. We learn how to build structured outputs with Pydantic, and the project can grow step by step with few dependencies.
- **Negative:** we write the plumbing ourselves (error handling, retries, the agent loop, cost tracking). Switching to another provider later means changing our code, since we are tied to the Anthropic SDK.
- **Revisit** if we need several providers or the plumbing becomes a burden.
