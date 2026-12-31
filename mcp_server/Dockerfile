# Image of the andes-bookings MCP server, for local development only.
# Build it from the repository root: the server imports the faredesk package and reads data/.
FROM python:3.12-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

# Dependencies first, so a change in the code does not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# faredesk is installed in editable mode: it finds data/ relative to its own source files.
COPY src/ src/
COPY mcp_server/ mcp_server/
COPY data/fare_rules/ data/fare_rules/
RUN uv sync --frozen --no-dev

RUN useradd --no-create-home appuser
USER appuser

EXPOSE 8000
# 0.0.0.0 inside the container; docker-compose.yml publishes the port on localhost only.
CMD [".venv/bin/python", "mcp_server/server.py", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8000"]
