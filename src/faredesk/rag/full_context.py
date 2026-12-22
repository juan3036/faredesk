"""Answer a policy question with every fare rule document in the system prompt, no retrieval.

The baseline for RAG: the model sees all of data/fare_rules/, in a fixed order, inside one
system block marked for prompt caching, so every question after the first reads the documents
from the cache. The answer schema (RuleAnswer) and the citation check are the ones of
faredesk.rag.answer; a citation is valid when it names any section that exists in the documents.
"""

from collections.abc import Collection, Sequence
from html import escape
from pathlib import Path

import anthropic
from anthropic.types import MessageParam, TextBlockParam
from pydantic import ValidationError

from faredesk.booking import FareFamily
from faredesk.llm import Effort, LLMError, get_client
from faredesk.pricing import get_price
from faredesk.rag.answer import (
    DEFAULT_MODEL,
    PolicyAnswer,
    PolicyCall,
    SectionKey,
    citation_key,
    format_question,
    run_policy_call,
    to_fare_family,
)
from faredesk.rag.chunking import FareRuleDocument, split_sections
from faredesk.rag.ingest import FARE_RULES_DIR, load_documents

# src/faredesk/rag/full_context.py -> repository root is three levels above this package.
PROMPT_PATH = Path(__file__).resolve().parents[3] / "prompts" / "policy_answer_full_context.md"


def load_instructions(path: Path = PROMPT_PATH) -> str:
    """Read the full-context answer instructions."""
    return path.read_text(encoding="utf-8")


def format_rule_doc(document: FareRuleDocument) -> str:
    """One document as <rule_doc doc_id="..." title="...">markdown</rule_doc>."""
    attributes = f'doc_id="{escape(document.doc_id)}" title="{escape(document.title)}"'
    return f"<rule_doc {attributes}>\n{document.text.strip()}\n</rule_doc>"


def format_rule_docs(documents: Sequence[FareRuleDocument]) -> str:
    """Every document, sorted by doc_id so the cached prefix is byte-identical on each call."""
    ordered = sorted(documents, key=lambda document: document.doc_id)
    return "\n\n".join(format_rule_doc(document) for document in ordered)


def build_system(instructions: str, documents: Sequence[FareRuleDocument]) -> list[TextBlockParam]:
    """The instructions, then the documents in a block that ends the cached prefix."""
    return [
        {"type": "text", "text": instructions.strip()},
        {
            "type": "text",
            "text": format_rule_docs(documents),
            "cache_control": {"type": "ephemeral"},
        },
    ]


def section_keys(documents: Sequence[FareRuleDocument]) -> frozenset[SectionKey]:
    """Every numbered section of every document, headings without text of their own included."""
    return frozenset(
        citation_key(document.doc_id, section.number)
        for document in documents
        for section in split_sections(document.text)
    )


class FullContextCall(PolicyCall):
    """A PolicyCall without chunks: the documents are in the system prompt, and a citation may
    point to any section they contain."""

    valid_sections: frozenset[SectionKey]

    def messages(self) -> list[MessageParam]:
        return [{"role": "user", "content": format_question(self.question, self.fare_family)}]

    def allowed_keys(self) -> Collection[SectionKey]:
        return self.valid_sections

    def describe_allowed(self) -> str:
        return f"none of the {len(self.valid_sections)} sections of the documents matches"


def answer_full_context(
    question: str,
    fare_family: FareFamily | str | None,
    *,
    model: str = DEFAULT_MODEL,
    effort: Effort = Effort.HIGH,
    client: anthropic.Anthropic | None = None,
    documents: Sequence[FareRuleDocument] | None = None,
    instructions: str | None = None,
) -> PolicyAnswer:
    """Answer the question with every fare rule document in the system prompt.

    documents defaults to everything in data/fare_rules/; pass them to avoid reading the files on
    every call. The result has no chunks and retrieval_ms=0.

    Raises ValueError for an unknown fare family, a model without a price or no documents,
    OSError if the files cannot be read and LLMError if the request fails.
    """
    family = to_fare_family(fare_family)
    get_price(model)  # Fail before paying for a request whose cost cannot be computed.
    documents = list(documents) if documents is not None else load_documents(FARE_RULES_DIR)
    if not documents:
        raise ValueError("No fare rule documents to put in the prompt.")

    try:
        client = client or get_client()
    except ValidationError as error:
        raise LLMError(f"Invalid settings: {error}") from error

    call = FullContextCall(
        question=question,
        fare_family=family,
        model=model,
        effort=effort,
        chunks=[],
        retrieval_ms=0,
        valid_sections=section_keys(documents),
    )
    system = build_system(
        instructions if instructions is not None else load_instructions(), documents
    )
    return run_policy_call(call, client, system)
