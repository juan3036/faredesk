from types import TracebackType
from typing import Any, Self, cast

import psycopg
import pytest

from faredesk.rag.search import (
    SEARCH_CHUNKS,
    RetrievedChunk,
    format_results,
    preview,
    search_params,
    search_rules,
)


class FakeEmbedder:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        return [0.5, 0.25]


class FakeCursor:
    """Records the executed query and returns preset rows."""

    def __init__(self, rows: list[RetrievedChunk]) -> None:
        self.rows = rows
        self.executed: list[tuple[str, dict[str, Any]]] = []

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None

    def execute(self, query: str, params: dict[str, Any]) -> Self:
        self.executed.append((query, params))
        return self

    def fetchall(self) -> list[RetrievedChunk]:
        return self.rows


class FakeConnection:
    def __init__(self, cursor: FakeCursor) -> None:
        self._cursor = cursor

    def cursor(self, row_factory: object = None) -> FakeCursor:
        return self._cursor


def make_chunk(score: float = 0.8, content: str = "Refunds are allowed.") -> RetrievedChunk:
    return RetrievedChunk(
        doc_id="fare_classic",
        section_number="4.2",
        heading="Refund",
        content=content,
        context_prefix="Conditions of Carriage: Classic Fare > 4.2 Refund",
        score=score,
    )


def test_search_params_with_family_and_defaults() -> None:
    params = search_params([0.1, 0.2], "Classic", 5, "section")

    assert params == {
        "embedding": "[0.1,0.2]",
        "strategy": "section",
        "fare_family": "Classic",
        "k": 5,
    }


def test_search_params_without_family_leaves_the_filter_null() -> None:
    assert search_params([0.1], None, 3, "fixed")["fare_family"] is None


@pytest.mark.parametrize(
    ("family", "k", "strategy", "message"),
    [
        ("Premium", 5, "section", "Unknown fare family"),
        ("all", 5, "section", "Unknown fare family"),
        ("Classic", 0, "section", "k must be at least 1"),
        ("Classic", 5, "paragraph", "Unknown chunk strategy"),
    ],
)
def test_search_params_rejects_bad_filters(
    family: str, k: int, strategy: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        search_params([0.1], family, k, strategy)


def test_search_query_filters_family_with_the_special_cases() -> None:
    assert "fare_family IN (%(fare_family)s, 'all')" in SEARCH_CHUNKS
    assert "1 - (embedding <=> %(embedding)s::vector) AS score" in SEARCH_CHUNKS


def test_search_rules_embeds_the_query_and_runs_the_search() -> None:
    cursor = FakeCursor([make_chunk()])
    embedder = FakeEmbedder()

    result = search_rules(
        "¿Puedo pedir reembolso?",
        "Flex",
        k=2,
        embedder=embedder,
        connection=cast(psycopg.Connection, FakeConnection(cursor)),
    )

    assert result == [make_chunk()]
    assert embedder.queries == ["¿Puedo pedir reembolso?"]
    query, params = cursor.executed[0]
    assert query == SEARCH_CHUNKS
    assert params["fare_family"] == "Flex"
    assert params["k"] == 2
    assert params["strategy"] == "section"


def test_search_rules_rejects_an_empty_query() -> None:
    with pytest.raises(ValueError, match="empty"):
        search_rules("   ", None, embedder=FakeEmbedder())


def test_preview_flattens_and_cuts_long_content() -> None:
    assert preview("a\n\nb   c") == "a b c"
    assert preview("x" * 120) == "x" * 100 + "..."


def test_format_results_numbers_rows_and_shows_section() -> None:
    table = format_results([make_chunk(0.91234), make_chunk(0.5, "Second\nchunk")])
    lines = table.splitlines()

    assert lines[0].split() == ["#", "score", "section", "content"]
    assert lines[2].split()[:4] == ["1", "0.912", "fare_classic", "§4.2"]
    assert lines[3].endswith("Second chunk")
