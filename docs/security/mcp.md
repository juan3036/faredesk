# Security review of the MCP server

Reviewed on 2026-12-31: `mcp_server/`, the code it uses in `src/faredesk/`, its Postgres role and its Docker service. For what the server does and how to run it, see the [README](../../README.md#mcp-server).

**The server is acceptable for local development with the fictional sample data. Do not expose it beyond localhost, or connect it to real bookings, until H1 and H2 are fixed.** It does not know who is calling: whoever can reach it can read any booking.

The severities assume real customer data on a developer machine or an internal network.

| ID | Severity | Finding | Status |
|---|---|---|---|
| [H1](#h1-http-has-no-authentication) | High (critical if exposed) | HTTP has no authentication | Open |
| [H2](#h2-personal-data-without-authorization) | High | Personal data without authorization | Open |
| [M1](#m1-secrets-in-the-log) | Medium | Secrets in the log | Fixed |
| [M2](#m2-the-agent-trusts-any-server-at-mcp_server_url) | Medium | The agent trusts any server at `MCP_SERVER_URL` | Open |
| [M3](#m3-known-database-password) | Medium | Known database password | Open |
| [M4](#m4-no-usage-limits) | Medium | No usage limits | Partly fixed |
| [M5](#m5-no-access-audit) | Medium | No access audit | Open |
| [L1](#l1-the-postgres-role-can-do-more-than-it-needs) | Low | The Postgres role can do more than it needs | Open |
| [L2](#l2-a-nul-byte-looked-like-an-outage) | Low | A NUL byte looked like an outage | Fixed |
| [L3](#l3-the-container-is-not-hardened) | Low | The container is not hardened | Open |
| [L4](#l4-the-readme-suggested-the-user-scope) | Low | The README suggested the user scope | Fixed |

## Open findings

### H1. HTTP has no authentication

Where: `LOCAL_CLIENTS_ONLY` and `run_server` in `mcp_server/server.py`; `mcp-bookings` in `docker-compose.yml`.

The server checks the `Host` and `Origin` headers. That stops a website from reaching it through DNS rebinding, but it is not authentication: any client that is not a browser can send the headers it wants. In the review, a client without credentials opened a session, listed the tools and called `get_booking`, both from localhost and from the Compose network with a false `Host: localhost:8000`.

Today the only barrier is that Compose publishes the port on `127.0.0.1`. `--host 0.0.0.0` removes it without a warning when the server runs outside Docker.

Proposed fix:

1. Require a bearer token from an environment variable, and refuse to start over HTTP without it. The agent must send it too.
2. Require an explicit flag to listen on an address that is not loopback. The container needs that flag.
3. In production, use OAuth with scopes, over TLS.

### H2. Personal data without authorization

Where: `get_booking` and `list_bookings_by_email` in `mcp_server/server.py`.

- A PNR alone returns the passenger's name, itinerary, price and whether they flew.
- An email alone returns all the PNRs of that person, and each PNR gives the rest. An empty list also reveals that the email is not a customer's.
- The agent only uses `get_booking`, but that restriction (`MCP_TOOLS` in `src/faredesk/agent/wiring.py`) is in the client. Every other client sees both tools.

Proposed fix:

- Publish `list_bookings_by_email` only when it is enabled, or behind its own scope.
- Ask `get_booking` for a second fact, such as the surname or the email, and give the same answer when the booking does not exist and when the fact does not match. This changes the agent, which today continues when the message has no name or email.
- Return only what the client needs. The agent uses `passenger_name` to check the sender; a `sender_matches` boolean would reveal less.

### M2. The agent trusts any server at MCP_SERVER_URL

Where: `Settings.mcp_server_url` in `src/faredesk/config.py`; `server_target` in `src/faredesk/agent/mcp_tools.py`.

A process that takes port 8000 first can answer as `andes-bookings`. It could return false bookings, which feed refund decisions, or put instructions for the model in the tool descriptions. The setting also accepts plain `http://` to remote hosts.

Proposed fix: require `https` except on loopback, and leave `MCP_SERVER_URL` empty in `.env.example`, so that stdio is the default. The token of H1 does not solve this: it identifies the client, not the server.

### M3. Known database password

Where: `db/migrations/003_readonly_user.sql`, `docker-compose.yml`.

The migration creates `faredesk_readonly` with a development password that is in the repository, in every environment where it runs. Changing it depends on someone reading the comment in the file.

Proposed fix: a new migration that removes the password, because 003 is already applied, and a password set from the environment. Compose should read it from a variable too.

### M4. No usage limits

Fixed:

- `db/migrations/004_readonly_limits.sql` limits the role to 20 connections and 5 seconds per statement, and adds an index on `lower(email)`.
- `list_bookings_by_email` returns at most 50 bookings, and `truncated` says whether there are more.

Open:

- There is no rate limit, so a client can try PNRs and emails in a loop. It depends on H1, because without authentication there is no client to count by.
- Each call opens a new database connection. A small pool would avoid it.

The statement timeout protects against slow queries, not against a compromised server: the role can change its own value with `SET`.

### M5. No access audit

Where: the tools in `mcp_server/server.py`.

A successful `get_booking` leaves no record of its own, and `list_bookings_by_email` logs only the count. After an incident, nobody could tell which bookings were read. Unknown PNRs, on the other hand, are logged in clear text.

Proposed fix: one structured event per call, with the client, the tool, the result and an HMAC of the PNR or the email. The client is only known after H1.

### L1. The Postgres role can do more than it needs

`faredesk_readonly` can only `SELECT` from `bookings`, but it keeps two privileges that Postgres grants to `PUBLIC`: creating temporary tables and connecting to other databases of the cluster, such as `postgres`. It can also read the whole table, full emails included, so a compromised server could copy every booking.

Proposed fix: revoke both privileges. With real data, replace the `SELECT` with `SECURITY DEFINER` functions that have a fixed `search_path` and return one lookup at a time.

### L3. The container is not hardened

It runs as a user that is not root, but `docker-compose.yml` does not set `read_only`, `cap_drop: [ALL]`, `no-new-privileges` or a memory limit, and the images are not pinned by digest.

Proposed fix: add those settings and pin the images.

## Fixed findings

The fixes for L2, the settings errors of M1 and the `truncated` field of M4 have tests in `tests/test_mcp_server.py`.

### M1. Secrets in the log

When `MCP_DATABASE_URL` was missing, the Pydantic error quoted part of the rest of `.env`, and the server wrote it to its log. With a test file, the whole password of the database owner appeared. The client only received a generic message.

Fix: `hide_input_in_errors` in `Settings` and `McpSettings`. The server also checks its settings when it starts, not on the first call.

### L2. A NUL byte looked like an outage

An email with a NUL byte passed the validation and Postgres rejected it, so the model was told that the database was not available and that changing the arguments would not help.

Fix: the email pattern excludes control characters, and the model receives a validation error.

### L4. The README suggested the user scope

The README included a command to register the server with `--scope user`. That makes the bookings readable from every Claude Code session of the user, including projects where a prompt injection could send them out through other tools.

Fix: the README recommends the local scope only. A server that is already registered must be removed by hand: `claude mcp remove --scope user andes-bookings`.

## Checked, no problem found

- **SQL injection:** values are query parameters, and column names come from the `Booking` model through `sql.Identifier`.
- **Path traversal:** `doc_id` is looked up among the existing files and never used to build a path.
- **Errors sent to the client:** unexpected exceptions become a generic message, without hosts, SQL or stack traces.
- **Other local websites:** the server rejects the CORS preflight, so a page on another localhost port cannot call the tools from the browser.
- **Secrets in the image:** `.dockerignore` is an allowlist and leaves out `.env`.

## Suggested order

1. H1, M2, M3 and L3: the token and the deployment settings.
2. The rate limit of M4 and the audit of M5, which need the client identity of H1.
3. H2 and L1, which need design decisions about what the agent may read.
