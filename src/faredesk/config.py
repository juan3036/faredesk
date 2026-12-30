from pathlib import Path

from pydantic import HttpUrl, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# src/faredesk/config.py -> the repository root is two levels above this package.
REPOSITORY_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    """Application settings, read from environment variables and the .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    anthropic_api_key: SecretStr
    database_url: SecretStr
    # Without it, the agent launches mcp_server/server.py and talks to it over stdio.
    mcp_server_url: HttpUrl | None = None


class McpSettings(BaseSettings):
    """Settings of the MCP server: only the read-only connection, never the owner's or the API key.

    The path of .env is absolute because the MCP client chooses the working directory.
    """

    model_config = SettingsConfigDict(
        env_file=REPOSITORY_ENV_FILE,
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    mcp_database_url: SecretStr
