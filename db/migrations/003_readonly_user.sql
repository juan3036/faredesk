-- Login used by the MCP server (mcp_server/server.py). It can read bookings and nothing else:
-- even a bug in the server cannot modify data, because Postgres rejects the statement.
--
-- The password is for the local development database only, like the ones in .env.example.
-- Anywhere else, change it after migrating: ALTER ROLE faredesk_readonly PASSWORD '...';
DO $$
BEGIN
    -- Roles belong to the whole Postgres cluster, not to one database, so the role may already
    -- exist if another database of the same cluster ran this migration.
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'faredesk_readonly') THEN
        CREATE ROLE faredesk_readonly LOGIN PASSWORD 'faredesk_readonly_dev'
            NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
END
$$;

GRANT USAGE ON SCHEMA public TO faredesk_readonly;
GRANT SELECT ON bookings TO faredesk_readonly;
