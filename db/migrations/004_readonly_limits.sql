-- Limits for the login of the MCP server, so that a client that calls it in a loop cannot use up
-- Postgres. Like the role itself, they apply to the whole cluster, and only to new sessions.
ALTER ROLE faredesk_readonly CONNECTION LIMIT 20;
ALTER ROLE faredesk_readonly SET statement_timeout = '5s';

-- Used by the search by email, which compares lower(email).
CREATE INDEX bookings_email_lower_idx ON bookings (lower(email));
