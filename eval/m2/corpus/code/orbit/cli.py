"""Command-line entry points."""

from __future__ import annotations

import json
import sys

import typer

from orbit.search import search_documents

app = typer.Typer(no_args_is_help=True)


@app.command()
def search(
    query: str,
    fail_on_empty: bool = typer.Option(
        False,
        "--fail-on-empty",
        help="Exit 3 when the search completed and matched nothing.",
    ),
) -> None:
    """Search the project's collections and print the payload."""
    payload = search_documents(query, collections=[])
    typer.echo(json.dumps(payload))
    if fail_on_empty and not payload:
        # Three distinct outcomes: 0 answered, 1 broken, 2 invalid, 3 empty.
        raise typer.Exit(code=3)


def main() -> None:
    app()


if __name__ == "__main__":
    sys.exit(main())
