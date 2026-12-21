"""Chunk the documents of data/fare_rules/, embed the chunks and store them in fare_rule_chunks."""

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import psycopg

from faredesk.rag.chunking import (
    Chunk,
    ChunkStrategy,
    FareRuleDocument,
    chunk_by_section,
    chunk_fixed,
    parse_document,
)

if TYPE_CHECKING:
    # Type-only import: loading fastembed (onnxruntime) is slow and the CLI imports this module.
    from faredesk.rag.embeddings import Embedder

# data/ lives at the repository root, outside the package, like prompts/ and evals/.
FARE_RULES_DIR = Path(__file__).resolve().parents[3] / "data" / "fare_rules"

CHUNKERS: dict[ChunkStrategy, Callable[[FareRuleDocument], list[Chunk]]] = {
    ChunkStrategy.SECTION: chunk_by_section,
    ChunkStrategy.FIXED: chunk_fixed,
}

DELETE_CHUNKS = "DELETE FROM fare_rule_chunks WHERE chunk_strategy = %s"
INSERT_CHUNK = """
    INSERT INTO fare_rule_chunks (
        doc_id, fare_family, section_number, heading, content, context_prefix,
        chunk_strategy, embedding
    )
    VALUES (
        %(doc_id)s, %(fare_family)s, %(section_number)s, %(heading)s, %(content)s,
        %(context_prefix)s, %(chunk_strategy)s, %(embedding)s::vector
    )
"""


def load_documents(directory: Path = FARE_RULES_DIR) -> list[FareRuleDocument]:
    """Parse every markdown file of the folder; the file name (without .md) is the doc_id."""
    paths = sorted(directory.glob("*.md"))
    if not paths:
        raise ValueError(f"No markdown documents in {directory}.")
    return [parse_document(path.stem, path.read_text(encoding="utf-8")) for path in paths]


def build_chunks(documents: Sequence[FareRuleDocument], strategy: ChunkStrategy) -> list[Chunk]:
    """Chunk every document with one strategy."""
    chunker = CHUNKERS[strategy]
    return [chunk for doc in documents for chunk in chunker(doc)]


def embedding_input(chunk: Chunk) -> str:
    """The text that is vectorized: the context prefix, a newline and the content."""
    return f"{chunk.context_prefix}\n{chunk.content}"


def vector_literal(vector: Sequence[float]) -> str:
    """pgvector's text format, for example '[0.1,0.2]'; cast with ::vector in SQL."""
    return "[" + ",".join(repr(value) for value in vector) + "]"


def replace_chunks(
    connection: psycopg.Connection,
    strategy: ChunkStrategy,
    chunks: Sequence[Chunk],
    embeddings: Sequence[Sequence[float]],
) -> None:
    """Delete the chunks of the strategy and insert the new ones in a single transaction, so a
    failure leaves the previous chunks in place."""
    if len(chunks) != len(embeddings):
        raise ValueError(f"{len(chunks)} chunks but {len(embeddings)} embeddings.")
    rows = [
        {**chunk.model_dump(mode="json"), "embedding": vector_literal(embedding)}
        for chunk, embedding in zip(chunks, embeddings, strict=True)
    ]
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute(DELETE_CHUNKS, (strategy.value,))
        cursor.executemany(INSERT_CHUNK, rows)


def ingest(
    connection: psycopg.Connection,
    embedder: "Embedder",
    documents: Sequence[FareRuleDocument],
    strategy: ChunkStrategy,
) -> int:
    """Rebuild the chunks of one strategy and return how many were stored."""
    chunks = build_chunks(documents, strategy)
    # Embed before touching the database, so the transaction stays short.
    embeddings = embedder.embed_documents([embedding_input(chunk) for chunk in chunks])
    replace_chunks(connection, strategy, chunks, embeddings)
    return len(chunks)
