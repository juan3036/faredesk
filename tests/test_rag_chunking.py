import pytest

from faredesk.booking import FareFamily
from faredesk.rag.chunking import (
    ChunkStrategy,
    FareRuleDocument,
    chunk_by_section,
    chunk_fixed,
    example_sections,
    fare_family_for,
    is_within,
    parse_document,
    split_sections,
)
from faredesk.rag.ingest import build_chunks, embedding_input, vector_literal

SAMPLE = """\
# Conditions of Carriage: Basic Fare

## 1 Scope

These Conditions govern every Basic ticket.

## 2 Refunds

## 2.1 Entitlement

Taxes and fees only.

## 2.2 Method of Payment

Refunds go to the original payment method.
"""


def sample_doc() -> FareRuleDocument:
    return parse_document("fare_basic", SAMPLE)


def test_parse_document_reads_title_and_fare_family() -> None:
    doc = sample_doc()

    assert doc.title == "Conditions of Carriage: Basic Fare"
    assert doc.fare_family == FareFamily.BASIC
    assert doc.text.startswith("## 1 Scope")


def test_parse_document_requires_a_title() -> None:
    with pytest.raises(ValueError, match="title"):
        parse_document("fare_basic", "## 1 Scope\n\nText.")


@pytest.mark.parametrize(
    ("doc_id", "expected"),
    [("fare_flex", FareFamily.FLEX), ("fare_classic", FareFamily.CLASSIC), ("special_x", "all")],
)
def test_fare_family_for(doc_id: str, expected: str) -> None:
    assert fare_family_for(doc_id) == expected


@pytest.mark.parametrize("doc_id", ["fare_premium", "notes"])
def test_fare_family_for_rejects_unknown_ids(doc_id: str) -> None:
    with pytest.raises(ValueError, match=doc_id):
        fare_family_for(doc_id)


def test_split_sections_finds_every_numbered_heading() -> None:
    sections = split_sections(sample_doc().text)

    assert [(s.number, s.heading) for s in sections] == [
        ("1", "Scope"),
        ("2", "Refunds"),
        ("2.1", "Entitlement"),
        ("2.2", "Method of Payment"),
    ]
    assert sections[1].body == ""
    assert sections[2].body == "Taxes and fees only."


def test_chunk_by_section_makes_one_chunk_per_section_with_text() -> None:
    chunks = chunk_by_section(sample_doc())

    # Section 2 has no text of its own and is skipped.
    assert [c.section_number for c in chunks] == ["1", "2.1", "2.2"]
    first = chunks[1]
    assert first.doc_id == "fare_basic"
    assert first.fare_family == FareFamily.BASIC
    assert first.heading == "Entitlement"
    assert first.content == "Taxes and fees only."
    assert first.context_prefix == "Conditions of Carriage: Basic Fare > 2.1 Entitlement"
    assert first.chunk_strategy is ChunkStrategy.SECTION


def test_chunking_requires_numbered_sections() -> None:
    doc = parse_document("fare_basic", "# Title\n\nNo sections here.")

    with pytest.raises(ValueError, match="no numbered sections"):
        chunk_by_section(doc)
    with pytest.raises(ValueError, match="no numbered sections"):
        chunk_fixed(doc)


def test_chunk_fixed_windows_overlap_and_cover_the_text() -> None:
    doc = sample_doc()
    chunks = chunk_fixed(doc, size=60, overlap=20)

    # Windows start every 40 characters (0, 40, 80, 120, 160); the text has 181.
    assert len(doc.text) == 181
    assert len(chunks) == 5
    assert all(len(c.content) <= 60 for c in chunks)
    assert all(c.chunk_strategy is ChunkStrategy.FIXED for c in chunks)
    # The last 20 characters of a window open the next one.
    assert chunks[0].content.endswith("Basic ticket.\n\n##")
    assert chunks[1].content.startswith("y Basic ticket.")
    # The last window reaches the end of the document.
    assert chunks[-1].content == "ginal payment method."


def test_chunk_fixed_uses_the_section_where_the_window_starts() -> None:
    chunks = chunk_fixed(sample_doc(), size=60, overlap=20)

    # The window at 40 starts inside section 1 and runs into 2 and 2.1; the one at 120 starts
    # in the middle of the "## 2.2 ..." heading line.
    assert [c.section_number for c in chunks] == ["1", "1", "2.1", "2.2", "2.2"]
    assert chunks[2].heading == "Entitlement"
    assert chunks[2].context_prefix == "Conditions of Carriage: Basic Fare > 2.1 Entitlement"


def test_chunk_fixed_short_document_is_one_chunk() -> None:
    doc = sample_doc()

    chunks = chunk_fixed(doc)

    assert len(chunks) == 1
    assert chunks[0].content == doc.text.strip()
    assert chunks[0].section_number == "1"


@pytest.mark.parametrize(("size", "overlap"), [(0, 0), (100, 100), (100, -1)])
def test_chunk_fixed_rejects_bad_sizes(size: int, overlap: int) -> None:
    with pytest.raises(ValueError):
        chunk_fixed(sample_doc(), size=size, overlap=overlap)


def test_build_chunks_dispatches_by_strategy() -> None:
    docs = [sample_doc()]

    assert build_chunks(docs, ChunkStrategy.SECTION) == chunk_by_section(docs[0])
    assert build_chunks(docs, ChunkStrategy.FIXED) == chunk_fixed(docs[0])


def test_embedding_input_is_prefix_newline_content() -> None:
    chunk = chunk_by_section(sample_doc())[1]

    assert embedding_input(chunk) == (
        "Conditions of Carriage: Basic Fare > 2.1 Entitlement\nTaxes and fees only."
    )


def test_vector_literal_uses_pgvector_text_format() -> None:
    assert vector_literal([0.5, -1.0, 0.25]) == "[0.5,-1.0,0.25]"


EXAMPLES = """\
# Conditions of Carriage: Basic Fare

## 3 Baggage

## 3.4 Worked Example

One bag costs USD 55.

## 8 Worked Examples

Illustrative only.

## 8.1 Refund Requested 3 Days Before Departure

Taxes and fees only.

## 80 Unrelated

Not an example.
"""


def test_is_within_matches_the_section_and_its_sub_sections() -> None:
    assert is_within("8", "8")
    assert is_within("8.1", "8")
    assert not is_within("80", "8")
    assert not is_within("3", "3.4")


def test_example_sections_follow_the_heading_down_to_sub_sections() -> None:
    sections = split_sections(parse_document("fare_basic", EXAMPLES).text)

    assert example_sections(sections) == {"3.4", "8", "8.1"}


def test_chunk_prefix_marks_examples_only() -> None:
    chunks = chunk_by_section(parse_document("fare_basic", EXAMPLES))
    prefixes = {chunk.section_number: chunk.context_prefix for chunk in chunks}

    assert prefixes["8.1"] == (
        "Conditions of Carriage: Basic Fare > Worked example (illustrative, not a rule) > "
        "8.1 Refund Requested 3 Days Before Departure"
    )
    assert "Worked example (illustrative" in prefixes["3.4"]
    assert prefixes["80"] == "Conditions of Carriage: Basic Fare > 80 Unrelated"


def test_chunk_fixed_marks_windows_that_start_in_an_example() -> None:
    chunks = chunk_fixed(parse_document("fare_basic", EXAMPLES), size=40, overlap=0)

    marked = [c.section_number for c in chunks if "illustrative" in c.context_prefix]

    assert marked
    assert set(marked) <= {"3.4", "8", "8.1"}
