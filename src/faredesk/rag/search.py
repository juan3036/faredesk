"""Semantic search over fare_rule_chunks with pgvector's cosine distance operator (<=>)."""

from collections.abc import Sequence
from typing import Any, Protocol

import psycopg
from psycopg.rows import class_row
from pydantic import BaseModel, ConfigDict

from faredesk.booking import FareFamily
from faredesk.db import get_connection
from faredesk.rag.chunking import ChunkStrategy
from faredesk.rag.ingest import vector_literal

DEFAULT_K = 5
PREVIEW_LENGTH = 100

# score = 1 - cosine distance: 1 means same direction, 0 means unrelated.
# A NULL family means "no filter"; otherwise the family's chunks plus the special cases ('all').
SEARCH_CHUNKS = """
    SELECT doc_id, section_number, heading, content, context_prefix,
           1 - (embedding <=> %(embedding)s::vector) AS score
    FROM fare_rule_chunks
    WHERE chunk_strategy = %(strategy)s
      AND (%(fare_family)s::text IS NULL OR fare_family IN (%(fare_family)s, 'all'))
    ORDER BY embedding <=> %(embedding)s::vector
    LIMIT %(k)s
"""


class RetrievedChunk(BaseModel):
    """One search result: a chunk of fare_rule_chunks and its similarity to the query."""

    model_config = ConfigDict(frozen=True)

    doc_id: str
    section_number: str
    heading: str
    content: str
    # 'document title > section'; worked examples carry the example marker.
    context_prefix: str
    score: float


class QueryEmbedder(Protocol):
    """Anything that turns a query into a vector; Embedder in production, a fake in tests."""

    def embed_query(self, text: str) -> list[float]: ...


def search_params(
    embedding: Sequence[float], fare_family: str | None, k: int, strategy: str
) -> dict[str, Any]:
    """Validate the filters and build the parameters of SEARCH_CHUNKS."""
    if k < 1:
        raise ValueError(f"k must be at least 1, got {k}.")
    try:
        chunk_strategy = ChunkStrategy(strategy)
    except ValueError as error:
        valid = ", ".join(s.value for s in ChunkStrategy)
        raise ValueError(
            f"Unknown chunk strategy '{strategy}'; expected one of: {valid}."
        ) from error
    family: str | None = None
    if fare_family is not None:
        try:
            family = FareFamily(fare_family).value
        except ValueError as error:
            valid = ", ".join(f.value for f in FareFamily)
            raise ValueError(
                f"Unknown fare family '{fare_family}'; expected one of: {valid}."
            ) from error
    return {
        "embedding": vector_literal(embedding),
        "strategy": chunk_strategy.value,
        "fare_family": family,
        "k": k,
    }


def fetch_chunks(connection: psycopg.Connection, params: dict[str, Any]) -> list[RetrievedChunk]:
    """Run SEARCH_CHUNKS and return the rows, best score first."""
    with connection.cursor(row_factory=class_row(RetrievedChunk)) as cursor:
        return cursor.execute(SEARCH_CHUNKS, params).fetchall()


def search_rules(
    query: str,
    fare_family: str | None,
    k: int = DEFAULT_K,
    strategy: str = "section",
    *,
    embedder: QueryEmbedder | None = None,
    connection: psycopg.Connection | None = None,
) -> list[RetrievedChunk]:
    """Return the k chunks closest to the query.

    With a fare family, only that family's chunks and the special cases (fare_family 'all') are
    searched; with None, every chunk is. Pass an embedder or a connection to reuse them; otherwise
    new ones are created.
    """
    if not query.strip():
        raise ValueError("The query is empty.")
    if embedder is None:
        from faredesk.rag.embeddings import Embedder

        embedder = Embedder()
    # Validate before connecting, so a bad filter fails without touching the database.
    params = search_params(embedder.embed_query(query), fare_family, k, strategy)
    if connection is not None:
        return fetch_chunks(connection, params)
    with get_connection() as new_connection:
        return fetch_chunks(new_connection, params)


def preview(content: str, length: int = PREVIEW_LENGTH) -> str:
    """The first `length` characters of the content on one line, with '...' when cut."""
    flat = " ".join(content.split())
    return flat if len(flat) <= length else flat[:length] + "..."


def format_results(chunks: Sequence[RetrievedChunk]) -> str:
    """A plain-text table: position, score, section (doc_id and number) and a content preview."""
    rows = [
        (
            str(position),
            f"{chunk.score:.3f}",
            f"{chunk.doc_id} §{chunk.section_number}",
            preview(chunk.content),
        )
        for position, chunk in enumerate(chunks, start=1)
    ]
    header = ("#", "score", "section", "content")
    # The last column is not padded, so long previews do not add trailing spaces.
    widths = [max(len(row[i]) for row in [header, *rows]) for i in range(3)]

    def line(cells: tuple[str, str, str, str]) -> str:
        padded = (cell.ljust(width) for cell, width in zip(cells[:3], widths, strict=True))
        return "  ".join(padded) + "  " + cells[3]

    separator = "  ".join("-" * width for width in widths) + "  " + "-" * len(header[3])
    return "\n".join([line(header), separator, *(line(row) for row in rows)])
