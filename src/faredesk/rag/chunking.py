"""Split the conditions-of-carriage documents of data/fare_rules/ into chunks for retrieval.

Every function here is pure: it takes a parsed document and returns chunks, without reading
files or calling the embedding model.
"""

import re
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict

from faredesk.booking import FareFamily

TITLE_PATTERN = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)
# For example "## 4.2 Amount of the Refund": a number such as 4 or 4.2, then the heading.
SECTION_PATTERN = re.compile(r"^#{2,6}\s+(\d+(?:\.\d+)*)\.?\s+(.+?)\s*$", re.MULTILINE)

FARE_DOC_PREFIX = "fare_"
SPECIAL_DOC_PREFIX = "special_"

DEFAULT_CHUNK_SIZE = 800
DEFAULT_CHUNK_OVERLAP = 150


class ChunkStrategy(StrEnum):
    """How a document is split; stored in fare_rule_chunks.chunk_strategy."""

    SECTION = "section"
    FIXED = "fixed"


class Section(BaseModel):
    """A numbered section of a document and where it starts in the document text."""

    model_config = ConfigDict(frozen=True)

    number: str
    heading: str
    start: int  # offset of the heading line in FareRuleDocument.text
    body: str  # text after the heading line, up to the next heading


class FareRuleDocument(BaseModel):
    """One markdown document of data/fare_rules/, already split into title and text."""

    model_config = ConfigDict(frozen=True)

    doc_id: str
    fare_family: FareFamily | Literal["all"]
    title: str
    text: str  # everything after the title line


class Chunk(BaseModel):
    """A piece of a document ready to be embedded; mirrors a row of fare_rule_chunks."""

    model_config = ConfigDict(frozen=True)

    doc_id: str
    fare_family: FareFamily | Literal["all"]
    section_number: str
    heading: str
    content: str
    context_prefix: str
    chunk_strategy: ChunkStrategy


def fare_family_for(doc_id: str) -> FareFamily | Literal["all"]:
    """Map a document id to its fare family: fare_basic -> Basic, special_* -> all."""
    if doc_id.startswith(SPECIAL_DOC_PREFIX):
        return "all"
    if doc_id.startswith(FARE_DOC_PREFIX):
        name = doc_id.removeprefix(FARE_DOC_PREFIX).capitalize()
        try:
            return FareFamily(name)
        except ValueError as error:
            raise ValueError(f"Unknown fare family in document id {doc_id!r}.") from error
    raise ValueError(
        f"Document id {doc_id!r} must start with {FARE_DOC_PREFIX!r} or {SPECIAL_DOC_PREFIX!r}."
    )


def parse_document(doc_id: str, markdown: str) -> FareRuleDocument:
    """Read the title (the first '# ' line) and keep the rest of the markdown as the text."""
    match = TITLE_PATTERN.search(markdown)
    if match is None:
        raise ValueError(f"Document {doc_id!r} has no '# ' title line.")
    return FareRuleDocument(
        doc_id=doc_id,
        fare_family=fare_family_for(doc_id),
        title=match.group(1),
        text=markdown[match.end() :].strip("\n"),
    )


def split_sections(text: str) -> list[Section]:
    """Find every numbered heading; each section runs until the next heading."""
    matches = list(SECTION_PATTERN.finditer(text))
    sections: list[Section] = []
    for index, match in enumerate(matches):
        body_end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        sections.append(
            Section(
                number=match.group(1),
                heading=match.group(2),
                start=match.start(),
                body=text[match.end() : body_end].strip(),
            )
        )
    return sections


def build_context_prefix(title: str, section: Section) -> str:
    """For example 'Conditions of Carriage: Basic Fare > 4.2 Amount of the Refund'."""
    return f"{title} > {section.number} {section.heading}"


def _make_chunk(
    doc: FareRuleDocument, section: Section, content: str, strategy: ChunkStrategy
) -> Chunk:
    return Chunk(
        doc_id=doc.doc_id,
        fare_family=doc.fare_family,
        section_number=section.number,
        heading=section.heading,
        content=content,
        context_prefix=build_context_prefix(doc.title, section),
        chunk_strategy=strategy,
    )


def _require_sections(doc: FareRuleDocument) -> list[Section]:
    sections = split_sections(doc.text)
    if not sections:
        raise ValueError(f"Document {doc.doc_id!r} has no numbered sections.")
    return sections


def chunk_by_section(doc: FareRuleDocument) -> list[Chunk]:
    """One chunk per numbered section; the heading goes to the prefix, not to the content.

    Sections with no text of their own (a heading followed directly by a sub-heading) are
    skipped, because they would only add noise to the search.
    """
    return [
        _make_chunk(doc, section, section.body, ChunkStrategy.SECTION)
        for section in _require_sections(doc)
        if section.body
    ]


def section_at(sections: list[Section], offset: int) -> Section:
    """The section that contains a character offset; text before the first heading counts
    as part of the first section."""
    current = sections[0]
    for section in sections:
        if section.start > offset:
            break
        current = section
    return current


def chunk_fixed(
    doc: FareRuleDocument,
    size: int = DEFAULT_CHUNK_SIZE,
    overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> list[Chunk]:
    """Windows of `size` characters over the whole text, each starting `size - overlap`
    characters after the previous one. Section metadata is that of the section where the
    window starts."""
    if size <= 0:
        raise ValueError("size must be greater than 0.")
    if not 0 <= overlap < size:
        raise ValueError("overlap must be at least 0 and smaller than size.")

    sections = _require_sections(doc)
    step = size - overlap
    chunks: list[Chunk] = []
    for start in range(0, len(doc.text), step):
        content = doc.text[start : start + size].strip()
        if content:
            chunks.append(
                _make_chunk(doc, section_at(sections, start), content, ChunkStrategy.FIXED)
            )
        # The window already reached the end; another one would only repeat the overlap.
        if start + size >= len(doc.text):
            break
    return chunks
