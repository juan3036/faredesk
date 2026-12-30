"""Builds the real ToolRegistry: get_booking over MCP, the other tools in this process.

Import it only when it is needed: loading fastembed, onnxruntime and mcp is slow.
"""

from collections.abc import Iterator
from contextlib import contextmanager

from faredesk.agent.mcp_tools import connect_mcp, server_target
from faredesk.agent.tools import ToolDependencies, ToolName, ToolRegistry, read_booking
from faredesk.config import Settings
from faredesk.db import connect
from faredesk.rag.embeddings import Embedder
from faredesk.rag.search import search_rules
from faredesk.reference import REFERENCE_NOW

# The server also publishes list_bookings_by_email; the agent works from the PNR only.
MCP_TOOLS = (ToolName.GET_BOOKING.value,)


@contextmanager
def open_registry() -> Iterator[ToolRegistry]:
    """The tools of the agent, connected until the block ends. Every call reuses the connections.

    The database connection is only for the fare rules; bookings come from the MCP server.
    """
    settings = Settings()  # pyright: ignore[reportCallIssue]  # values come from the environment
    # Autocommit: no transaction stays open while the model is thinking.
    with (
        connect(settings.database_url, autocommit=True) as connection,
        connect_mcp(server_target(settings), MCP_TOOLS) as remote,
    ):
        embedder = Embedder()
        deps = ToolDependencies(
            find_booking=lambda pnr: read_booking(remote, pnr),
            search_rules=lambda question, family: search_rules(
                question, family, embedder=embedder, connection=connection
            ),
            now=REFERENCE_NOW,
        )
        yield ToolRegistry(deps, remote)
