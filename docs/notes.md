## Task T0.3
After running for first time the connection using the Anthropic API and command "faredesk ask "what is a PNR?". 

Results were: Input tokens: 15 | Output tokens: 438 | Cost: $0.000220 (Haiku).

docker compose up -- starts the vector db.

## Task T0.5
Using Opus 5.5

Command: uv run python scripts/generate_messages.py

msg-001..msg-010  $0.0423

msg-011..msg-020  $0.0230

msg-021..msg-030  $0.0373

msg-031..msg-040  $0.0324

data/messages.jsonl: 40 messages, $0.1350