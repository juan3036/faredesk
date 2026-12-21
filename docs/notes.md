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

## Task T1.2

Structured output, triage is the LLM response. This is the classification of a message received by the client. 

```json
{
  "message_id": "msg-001",
  "triage": {
    "reasoning": "Customer Valeria Alvarez asks whether she can travel another day or on another flight for booking LQL6J8, currently São Paulo to Lima on 20 December. This is a change request. Origin GRU and destination LIM are both in the allowed list. The new date is vague ('unos días después'), so requested_date is null. Current flight date is 2026-12-20; no year given, resolved to 2026 with today's date. No escalation reason, no suspicious instructions, not at airport.",
    "pnr": "LQL6J8",
    "passenger_name": "Valeria Alvarez",
    "origin": "GRU",
    "destination": "LIM",
    "current_flight_date": "2026-12-20",
    "requested_date": null,
    "request_type": "change",
    "secondary_type": null,
    "at_airport": false,
    "summary": "Passenger Valeria Alvarez (PNR LQL6J8, GRU-LIM on 2026-12-20) wants to change her flight to a later date or another flight, possibly a few days later; new date not specified, and her sister's wedding date and work leave are uncertain.",
    "needs_human": false,
    "escalation_category": null,
    "needs_human_reason": null,
    "suspicious_instructions": false
  },
  "model": "claude-haiku-5-5",
  "effort": "low",
  "input_tokens": 3460,
  "output_tokens": 391,
  "cost_usd": "0.0005415",
  "latency_ms": 3966,
  "failure": null
} 
```

## Task 2.2 

The ingest process result on the following data:

section: 170 chunks created.
fixed: 60 chunks created.
7 documents, total time 6.0 s. 