from importlib.metadata import version as package_version

import psycopg
import typer

from faredesk.db import check_database, get_connection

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
