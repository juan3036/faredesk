# FareDesk

FareDesk is a Python CLI that helps airline customer-support agents answer questions about bookings.
It stores booking data in Postgres (with pgvector) and uses Claude to produce structured answers.
It is an early-stage project built without LangChain or LangGraph.

## Run it

```bash
cp .env.example .env          # then set ANTHROPIC_API_KEY
docker compose up -d          # start Postgres + pgvector and the MCP server
uv sync                       # install dependencies
uv run faredesk db-migrate    # apply the SQL files in db/migrations/ that are not applied yet
uv run faredesk db-seed       # load the sample bookings
uv run faredesk ask "Hello"   # send a prompt to Claude
```

## Index the fare rules

`faredesk ingest` splits the documents in `data/fare_rules/` into chunks, embeds them locally with fastembed (`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`, 384 dimensions, no API key) and stores them in `fare_rule_chunks`. It deletes the chunks of the chosen strategy first, so it can be run again.

```bash
uv run faredesk ingest --strategy all   # section, fixed or all (default)
```

- `section`: one chunk per numbered section.
- `fixed`: 800-character windows with a 150-character overlap.

The first run downloads the model (about 120 MB) to fastembed's cache.

Embeddings live in Postgres with pgvector, next to the bookings ([ADR 0003](docs/adr/0003-pgvector.md)).

## Search the fare rules

`faredesk search` embeds a question and prints the closest chunks by cosine similarity, as a table with the score, the section and a preview of the content. Run `faredesk ingest` first.

```bash
uv run faredesk search "Can I change the date on a Basic ticket?" --family Basic
```

Options:

- `--family`: `Basic`, `Classic` or `Flex`. Searches that family's chunks plus the special cases. Omit it to search every chunk.
- `--k`: number of chunks to return (default 5).
- `--strategy`: `section` (default) or `fixed`.

### Retrieval quality

`faredesk retrieval-eval` runs the 46 in-scope questions of `evals/retrieval_set.jsonl` through every variant and writes `evals/results/h2_retrieval.md`. Recall@5 is the share of questions with a relevant section among the first 5 results:

| Variant | Recall@5 | Strict recall@5 | MRR |
|---|---:|---:|---:|
| section, family filter (default) | 65% | 54% | 0.459 |
| section, no filter | 59% | 50% | 0.422 |
| fixed, family filter | 46% | 28% | 0.284 |
| fixed, no filter | 41% | 24% | 0.269 |

Strict recall@5 counts only the expected section, not the also-relevant ones. A third of the questions get no relevant section in the top 5, so retrieval is the weak point of the RAG path ([ADR 0004](docs/adr/0004-rag-vs-full-context.md)).

## Ask a policy question

`faredesk policy-ask` answers a question about the fare rules with RAG. It retrieves the 5 closest section chunks (with the family filter when `--family` is given), asks Claude for a structured answer, and checks that every cited section was among the retrieved chunks.

```bash
uv run faredesk policy-ask "Can I get a refund on a Flex ticket?" --family Flex
```

It prints the answer, the cited and retrieved sections, the status, and the tokens, cost and latency. Run `faredesk ingest` first; it needs `ANTHROPIC_API_KEY`.

Options:

- `--family`: the passenger's fare family. Omit it if unknown.
- `--model`: model ID (default `claude-sonnet-5-5`).
- `--effort`: effort level (default `high`).
- `--json`: print the full result, retrieved chunks included, as JSON.

For the current corpus, full context answers better than RAG: 16 of 18 questions answered with the expected citation, against 5 of 18 ([ADR 0004](docs/adr/0004-rag-vs-full-context.md)). To compare both on the eval set:

```bash
uv run faredesk rag-vs-full   # writes evals/results/h2_rag_vs_full.md
```

## Triage a customer message

`faredesk triage` reads one message from `data/messages.jsonl` by id, classifies it and prints the result as JSON (`request_type`, `needs_human`, ...).

```bash
uv run faredesk triage --id msg-002 --prompt-version v2
```

Options:

- `--id`: message id, for example `msg-002` (required).
- `--model`: model ID (default `claude-haiku-5-5`).
- `--effort`: effort level (default `low`).
- `--prompt-version`: system prompt, `v1` (rules only) or `v2` (rules plus few-shot examples). The default is `v1`, but the recommended setting is `v2` ([ADR 0002](docs/adr/0002-model-for-classification.md)).
- `--path`: JSON Lines file with the messages (default `data/messages.jsonl`).

To compare every model, effort and prompt version on the labeled set in `evals/triage_set.jsonl`:

```bash
uv run faredesk triage-eval   # writes evals/results/h1_triage.md and the predictions CSV
```

## Propose a resolution

`faredesk propose` triages one message from `data/messages.jsonl` and, if triage lets it through, runs the agent, which reads the booking, applies the fare rules and drafts a reply. A support agent reviews the proposal: nothing is refunded, changed or sent.

```bash
uv run faredesk propose --id msg-001
```

It prints the request type, the decision (`approve`, `deny` or `escalate`), the amounts, the citations, the draft reply, the agent's turns and tools, and the total cost of both steps. Triage uses the settings of [ADR 0002](docs/adr/0002-model-for-classification.md).

If triage returns `request_type` `other` or `needs_human` true, the case is escalated without calling the agent.

The agent reads bookings only through the [MCP server](#mcp-server): `get_booking` is its tool, and `calculate_penalty` calls it too. `search_fare_rules`, `calculate_penalty` and `submit_proposal` run in the CLI process. If `MCP_SERVER_URL` is set, as in `.env.example`, the CLI uses the server that is already running at that address over Streamable HTTP; if it is empty, the CLI launches its own over stdio.

![Flowchart from the customer message to the proposal: triage, tool registry, agent loop, and the MCP server that supplies the booking](docs/img/agent-flow.png)

`faredesk propose` needs `ANTHROPIC_API_KEY`, `MCP_DATABASE_URL` (unless `MCP_SERVER_URL` is set), the seeded bookings and the indexed fare rules (`faredesk ingest`). Each agent run saves its conversation to `runs/`. Use `--path` to read another messages file.

### Fixed workflow vs agent

`run_fixed` (`src/faredesk/agent/fixed_workflow.py`) is the alternative to the agent: code always runs the same steps (`get_booking`, `search_fare_rules`, `calculate_penalty`) and the model is called once, to write the proposal. To compare both on the 5 messages of `evals/workflow_vs_agent_set.jsonl`:

```bash
uv run faredesk workflow-vs-agent   # writes evals/results/h3_workflow_vs_agent.md and .csv
```

Then review each proposal in the CSV against [domain.md](docs/domain.md), fill in `manual_correct` (`yes` or `no`) and `manual_notes`, and add the review to the report without calling the API:

```bash
uv run faredesk workflow-vs-agent --report-only
```

A new run refuses to overwrite a reviewed CSV unless you pass `--force`.

## MCP server

`mcp_server/server.py` is a read-only [MCP](https://modelcontextprotocol.io/) server, `andes-bookings`, that gives any MCP client access to the bookings and the fare rules, over stdio (default) or Streamable HTTP:

| Kind | Name | Returns |
|---|---|---|
| Tool | `get_booking(pnr)` | The booking, with the email masked (`a***@example.com`) |
| Tool | `list_bookings_by_email(email)` | PNR, route, departure and status of each booking |
| Resource | `fare-rules://{doc_id}` | A document of `data/fare_rules/`, in markdown |

It connects as `faredesk_readonly`, a Postgres user that can only `SELECT` from `bookings`. Run `faredesk db-migrate` to create it and copy `MCP_DATABASE_URL` from `.env.example` to `.env`. It does not need `ANTHROPIC_API_KEY`.

```bash
uv run mcp dev mcp_server/server.py                                                # MCP Inspector (needs npx)
claude mcp add andes-bookings -- uv --directory "$PWD" run python mcp_server/server.py  # Claude Code -- local, only faredesk can see the mcp
claude mcp add --scope user andes-bookings -- uv --directory "$PWD" run python mcp_server/server.py # Scope added for the user, so now the mcp is visible from any Claude Code session of the user.
```

### Over Streamable HTTP

The `mcp-bookings` service of `docker-compose.yml` runs the same server at `http://localhost:8000/mcp`:

```bash
docker compose up -d --build --wait mcp-bookings   # --build picks up changes in the code
```

To run it without Docker: `uv run python mcp_server/server.py --transport streamable-http`.

> **Local development only.** This endpoint has no authentication: whoever can reach it can read every booking. It is published on `127.0.0.1` only and rejects requests whose `Host` is not localhost. In production it would use OAuth.

# MCP Web Interface
```bash
docker compose up -d --wait mcp-bookings     # si no está corriendo
npx @modelcontextprotocol/inspector
```