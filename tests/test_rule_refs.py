"""Every reference in faredesk.policy.rule_refs must name a rule section that search_rules can
return: a section chunk of data/fare_rules/ that is not a worked example."""

import pytest

from faredesk.policy import rule_refs
from faredesk.policy.rule_refs import RuleRef
from faredesk.rag.chunking import EXAMPLE_MARKER, ChunkStrategy
from faredesk.rag.ingest import build_chunks, load_documents

ALL_REFS: dict[str, RuleRef] = {
    name: value for name, value in vars(rule_refs).items() if isinstance(value, RuleRef)
}

# What search_rules indexes by default: one chunk per section with text of its own.
INDEXED_RULE_SECTIONS: frozenset[tuple[str, str]] = frozenset(
    (chunk.doc_id, chunk.section_number)
    for chunk in build_chunks(load_documents(), ChunkStrategy.SECTION)
    if EXAMPLE_MARKER not in chunk.context_prefix
)


def test_there_are_references_to_check() -> None:
    assert ALL_REFS


@pytest.mark.parametrize("name", sorted(ALL_REFS))
def test_reference_points_to_an_indexed_rule_section(name: str) -> None:
    ref = ALL_REFS[name]

    assert (ref.doc_id, ref.section_number) in INDEXED_RULE_SECTIONS
