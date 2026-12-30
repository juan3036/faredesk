"""Adapter from an MCP server to the tools of the agent.

The MCP client is async and the agent loop is not, so the session lives in an event loop on a
background thread and every call blocks until its answer arrives.
"""

import logging
import os
import sys
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from anthropic.types import ToolParam
from anyio.from_thread import BlockingPortal, start_blocking_portal
from mcp import Client, MCPError, StdioServerParameters
from mcp.server import MCPServer
from mcp.types import TextContent
from mcp.types import Tool as McpTool

from faredesk.agent.tools import ToolResult, ToolServerError
from faredesk.config import Settings

logger = logging.getLogger(__name__)

# src/faredesk/agent/mcp_tools.py -> the repository root is three levels above this package.
SERVER_PATH = Path(__file__).resolve().parents[3] / "mcp_server" / "server.py"
TIMEOUT_SECONDS = 30.0

# A URL, a command to launch, or (in tests) a server in this process.
type ServerTarget = str | StdioServerParameters | MCPServer


def stdio_server() -> StdioServerParameters:
    """The command that launches andes-bookings with this same Python.

    The subprocess does not inherit the environment, so the API key and DATABASE_URL never reach
    it. MCP_DATABASE_URL is passed on if it is set; otherwise the server reads it from .env.
    """
    url = os.environ.get("MCP_DATABASE_URL")
    return StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER_PATH)],
        env={"MCP_DATABASE_URL": url} if url else None,
    )


def server_target(settings: Settings) -> ServerTarget:
    """MCP_SERVER_URL if it is set; otherwise the local server over stdio."""
    return str(settings.mcp_server_url) if settings.mcp_server_url else stdio_server()


def to_definition(tool: McpTool) -> ToolParam:
    """An MCP tool as the Messages API expects it.

    The schema goes as the server published it, without strict mode: the server validates the
    input and reports what is wrong as an error result.
    """
    return {
        "name": tool.name,
        "description": tool.description or "",
        "input_schema": tool.input_schema,
    }


async def list_all_tools(client: Client) -> list[McpTool]:
    """Every tool of the server, following the pagination."""
    page = await client.list_tools()
    tools = list(page.tools)
    while page.next_cursor is not None:
        page = await client.list_tools(cursor=page.next_cursor)
        tools.extend(page.tools)
    return tools


class McpTools:
    """The tools of one connected MCP server, with a blocking interface.

    allowed limits what the agent can see and call, so a tool added to the server does not reach
    the model by itself. None allows every tool.
    """

    def __init__(
        self, client: Client, portal: BlockingPortal, allowed: Sequence[str] | None = None
    ) -> None:
        self._client = client
        self._portal = portal
        published = {tool.name: tool for tool in self._wait(lambda: list_all_tools(client))}
        names = list(published) if allowed is None else allowed
        missing = [name for name in names if name not in published]
        if missing:
            raise ToolServerError(f"The MCP server has no tool named {', '.join(missing)}.")
        # Listed once: a stable order and text keep the request prefix cacheable.
        self._definitions = [to_definition(published[name]) for name in names]

    def _wait[T](self, request: Callable[[], Awaitable[T]]) -> T:
        try:
            return self._portal.call(request)
        except MCPError as error:
            raise ToolServerError(f"The MCP request failed: {error}") from error

    def definitions(self) -> list[ToolParam]:
        return list(self._definitions)

    def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        """Run one tool. Its own errors come back as a result; a broken session is raised."""
        result = self._wait(lambda: self._client.call_tool(name, arguments))
        texts: list[str] = []
        for block in result.content:
            if not isinstance(block, TextContent):
                raise ToolServerError(f"Tool {name} returned unsupported content: {block.type}.")
            texts.append(block.text)
        return ToolResult("\n".join(texts), result.is_error)


def root_cause(error: Exception) -> Exception:
    """The first real error inside the nested groups that the async client raises."""
    while isinstance(error, ExceptionGroup):
        error = error.exceptions[0]
    return error


@contextmanager
def connect_mcp(target: ServerTarget, allowed: Sequence[str] | None = None) -> Iterator[McpTools]:
    """Connect to an MCP server and close the session (and its subprocess) at the end."""
    with start_blocking_portal() as portal:
        client = Client(
            target, read_timeout_seconds=TIMEOUT_SECONDS, keep_open_on_network_error=True
        )
        session = portal.wrap_async_context_manager(client)
        try:
            session.__enter__()
        except Exception as error:
            raise ToolServerError(
                f"Could not connect to the MCP server: {root_cause(error)}"
            ) from error
        # Entered and closed by hand: a `with` would pass the errors of the caller through the
        # client, which wraps them in an ExceptionGroup that no `except LLMError` would catch.
        try:
            yield McpTools(client, portal, allowed)
        finally:
            try:
                session.__exit__(None, None, None)
            except Exception:
                logger.warning("The MCP session did not close cleanly", exc_info=True)
