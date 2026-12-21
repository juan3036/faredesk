# FareDesk

FareDesk is a Python CLI that helps airline customer-support agents answer questions about bookings.
It stores booking data in Postgres (with pgvector) and uses Claude to produce structured answers.
It is an early-stage project built without LangChain or LangGraph.

## Run it

```bash
cp .env.example .env          # then set ANTHROPIC_API_KEY
docker compose up -d          # start Postgres + pgvector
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

## Triage a customer message

`faredesk triage` reads one message from `data/messages.jsonl` by id, classifies it and prints the result as JSON (`request_type`, `needs_human`, ...).

```bash
uv run faredesk triage --id msg-002 --prompt-version v2
```

Options:

- `--id`: message id, for example `msg-002` (required).
- `--model`: model ID (default `claude-haiku-5-5`).
- `--effort`: effort level (default `low`).
- `--prompt-version`: system prompt, `v1` (rules only) or `v2` (rules plus few-shot examples). The default is `v1`, but the recommended setting is `v2` ([ADR 0002](docs/adr/0002-modelo-para-clasificar.md)).
- `--path`: JSON Lines file with the messages (default `data/messages.jsonl`).

To compare every model, effort and prompt version on the labeled set in `evals/triage_set.jsonl`:

```bash
uv run faredesk triage-eval   # writes evals/results/h1_triage.md and the predictions CSV
```
