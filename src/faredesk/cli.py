from importlib.metadata import version as package_version
from pathlib import Path
from typing import Annotated

import psycopg
import typer

from faredesk.db import check_database, get_connection
from faredesk.llm import Effort, LLMError, stop_warning
from faredesk.llm import ask as ask_model
from faredesk.seed import SeedError, load_bookings, upsert_bookings
from faredesk.triage.classify import PromptVersion, classify
from faredesk.triage.messages import MESSAGES_PATH, MessageNotFoundError, load_message

app = typer.Typer()


# Without a callback, Typer collapses a single-command app and "faredesk version" would fail.
@app.callback()
def main() -> None:
    """faredesk command line interface."""


@app.command()
def version() -> None:
    """Show the installed version."""
    typer.echo(package_version("faredesk"))


@app.command()
def db_check() -> None:
    """Show the Postgres version and whether the vector extension exists."""
    try:
        with get_connection() as connection:
            status = check_database(connection)
    except psycopg.OperationalError as error:
        typer.echo(f"Could not connect to the database: {error}", err=True)
        raise typer.Exit(code=1) from error
    typer.echo(f"Postgres version: {status.server_version}")
    typer.echo(f"vector extension: {'installed' if status.has_vector else 'missing'}")


@app.command()
def db_seed(
    path: Annotated[Path, typer.Option(help="JSON Lines file with the bookings.")] = Path(
        "data/bookings.jsonl"
    ),
) -> None:
    """Validate the bookings in a file and insert or update them in the database."""
    try:
        bookings = load_bookings(path)
        with get_connection() as connection:
            upsert_bookings(connection, bookings)
    except SeedError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    except psycopg.Error as error:
        typer.echo(f"Database error: {error}", err=True)
        raise typer.Exit(code=1) from error
    typer.echo(f"Seeded {len(bookings)} bookings from {path}.")


@app.command()
def ask(
    text: Annotated[str, typer.Argument(help="Prompt to send.")],
    model: Annotated[str, typer.Option(help="Model ID.")] = "claude-haiku-5-5",
    max_tokens: Annotated[int, typer.Option(min=1, help="Output token limit.")] = 1024,
    effort: Annotated[Effort, typer.Option(help="Effort level.")] = Effort.LOW,
    stream: Annotated[
        bool, typer.Option("--stream", help="Print the answer as it arrives.")
    ] = False,
) -> None:
    """Ask the model a question and show token usage and cost."""
    try:
        result = ask_model(
            text,
            model=model,
            max_tokens=max_tokens,
            effort=effort,
            stream=stream,
            on_text=lambda chunk: typer.echo(chunk, nl=False),
        )
    except (ValueError, LLMError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    # A streamed answer is already on screen; only the final newline is missing.
    typer.echo("" if stream else result.text)
    warning = stop_warning(result.stop_reason)
    if warning is not None:
        typer.echo(f"Warning: {warning}", err=True)
    typer.echo(
        f"Input tokens: {result.usage.input_tokens} | "
        f"Output tokens: {result.usage.output_tokens} | "
        f"Cost: ${result.cost_usd:.6f}"
    )


@app.command()
def triage(
    message_id: Annotated[str, typer.Option("--id", help="Message id, for example msg-001.")],
    model: Annotated[str, typer.Option(help="Model ID.")] = "claude-haiku-5-5",
    effort: Annotated[Effort, typer.Option(help="Effort level.")] = Effort.LOW,
    path: Annotated[Path, typer.Option(help="JSON Lines file with the messages.")] = MESSAGES_PATH,
    prompt_version: Annotated[
        PromptVersion, typer.Option(help="System prompt version: prompts/triage_<version>.md.")
    ] = PromptVersion.V1,
) -> None:
    """Triage one customer message and print the result as JSON."""
    try:
        message = load_message(message_id, path)
        result = classify(message, model=model, effort=effort, prompt_version=prompt_version)
    # ValueError also covers pydantic's ValidationError for an invalid line in the file.
    except (OSError, MessageNotFoundError, ValueError, LLMError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    typer.echo(result.model_dump_json(indent=2))
