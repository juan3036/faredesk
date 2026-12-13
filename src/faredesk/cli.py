from importlib.metadata import version as package_version

import typer

app = typer.Typer()


# Without a callback, Typer collapses a single-command app and "faredesk version" would fail.
@app.callback()
def main() -> None:
    """faredesk command line interface."""


@app.command()
def version() -> None:
    """Show the installed version."""
    typer.echo(package_version("faredesk"))
