# FareDesk

FareDesk is a Python CLI that helps airline customer-support agents answer questions about bookings.
It stores booking data in Postgres (with pgvector) and uses Claude to produce structured answers.
It is an early-stage project built without LangChain or LangGraph.

## Run it

```bash
cp .env.example .env          # then set ANTHROPIC_API_KEY
docker compose up -d          # start Postgres + pgvector
uv sync                       # install dependencies
uv run faredesk db-seed       # load the sample bookings
uv run faredesk ask "Hello"   # send a prompt to Claude
```
