from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import anthropic
import pytest
from anthropic.types import Usage

from faredesk.booking import FareFamily
from faredesk.rag.answer import AnswerStatus, CitedSection, RuleAnswer
from faredesk.rag.chunking import parse_document
from faredesk.rag.full_context import (
    PROMPT_PATH,
    answer_full_context,
    build_system,
    format_rule_doc,
    format_rule_docs,
    section_keys,
)
from faredesk.rag.ingest import FARE_RULES_DIR, load_documents

BASIC = parse_document(
    "fare_basic",
    "# Basic Fare\n\n## 4 Refunds\n\n## 4.2 Amount\n\nTaxes and fees only.\n",
)
SPECIAL = parse_document(
    "special_baggage", "# Baggage & Bags\n\n## 3 Bags\n\nUSD 45 for the first bag.\n"
)
DOCUMENTS = [SPECIAL, BASIC]
USAGE = Usage(
    input_tokens=40, output_tokens=200, cache_creation_input_tokens=0, cache_read_input_tokens=5_000
)


class FakeMessages:
    def __init__(self, parsed: RuleAnswer) -> None:
        self.parsed = parsed
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:  # noqa: ANN401
        self.calls.append(kwargs)
        content = [SimpleNamespace(type="text", text=self.parsed.model_dump_json())]
        return SimpleNamespace(
            content=content, stop_reason="end_turn", stop_details=None, usage=USAGE
        )


def rule_answer(cited: list[tuple[str, str]]) -> RuleAnswer:
    return RuleAnswer(
        rules_applied="r",
        answer="a",
        cited_sections=[CitedSection(doc_id=d, section_number=s) for d, s in cited],
        found=True,
    )


def run(cited: list[tuple[str, str]]) -> tuple[Any, FakeMessages]:  # noqa: ANN401
    messages = FakeMessages(rule_answer(cited))
    client = cast(anthropic.Anthropic, SimpleNamespace(messages=messages))
    result = answer_full_context(
        "How much is a bag?",
        "Basic",
        client=client,
        documents=DOCUMENTS,
        instructions="instructions",
    )
    return result, messages


def test_format_rule_doc_escapes_title() -> None:
    assert format_rule_doc(SPECIAL) == (
        '<rule_doc doc_id="special_baggage" title="Baggage &amp; Bags">\n'
        "## 3 Bags\n\nUSD 45 for the first bag.\n</rule_doc>"
    )


def test_documents_are_in_a_fixed_order() -> None:
    text = format_rule_docs(DOCUMENTS)

    assert text == format_rule_docs(list(reversed(DOCUMENTS)))
    assert text.index('doc_id="fare_basic"') < text.index('doc_id="special_baggage"')


def test_build_system_caches_the_documents_block() -> None:
    system = build_system("instructions\n", DOCUMENTS)

    assert system[0] == {"type": "text", "text": "instructions"}
    assert "cache_control" not in system[0]
    assert system[1].get("cache_control") == {"type": "ephemeral"}
    assert system[1]["text"].count("<rule_doc ") == 2


def test_section_keys_include_headings_without_text() -> None:
    assert section_keys(DOCUMENTS) == {
        ("fare_basic", "4"),
        ("fare_basic", "4.2"),
        ("special_baggage", "3"),
    }


def test_answer_with_valid_citations_sends_only_the_question() -> None:
    result, messages = run([("fare_basic", "§4.2"), ("special_baggage", "3")])

    assert result.status is AnswerStatus.ANSWERED
    assert result.chunks == []
    assert result.retrieval_ms == 0
    assert result.fare_family is FareFamily.BASIC
    assert result.cache_read_input_tokens == 5_000
    call = messages.calls[0]
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert call["system"][1]["cache_control"] == {"type": "ephemeral"}
    content = call["messages"][0]["content"]
    assert content.startswith("<question>\nFare family: Basic")
    assert "<rule" not in content


def test_citation_to_a_missing_section_is_invalid() -> None:
    result, _ = run([("fare_basic", "4.2"), ("fare_basic", "9.9")])

    assert result.status is AnswerStatus.INVALID_CITATION
    assert result.invalid_citations == [CitedSection(doc_id="fare_basic", section_number="9.9")]


def test_unknown_model_fails_before_the_request() -> None:
    with pytest.raises(ValueError, match="No price"):
        answer_full_context("q", None, model="gpt-x", client=cast(Any, None), documents=DOCUMENTS)


def test_real_documents_and_prompt_load() -> None:
    documents = load_documents(FARE_RULES_DIR)
    keys = section_keys(documents)

    assert len(documents) == 7
    assert ("special_airline_changes", "5") in keys
    assert ("fare_classic", "4.2") in keys
    assert "<rule_doc>" in PROMPT_PATH.read_text(encoding="utf-8")
    assert PROMPT_PATH.parent == Path(__file__).resolve().parents[1] / "prompts"
