import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import anthropic
import pytest
from anthropic.types import Usage

from faredesk.booking import FareFamily
from faredesk.llm import Effort, LLMError
from faredesk.rag import answer as answer_module
from faredesk.rag.answer import (
    PROMPT_PATH,
    AnswerStatus,
    CitedSection,
    NoChunksError,
    RuleAnswer,
    answer_from_chunks,
    answer_policy_question,
    answer_schema,
    build_user_content,
    decide_status,
    find_invalid_citations,
    format_rule,
    normalize_section,
    to_fare_family,
)
from faredesk.rag.search import RetrievedChunk

USAGE = Usage(input_tokens=2_000, output_tokens=300)
QUESTION = "How much do I get back if I cancel 10 days before departure?"


def chunk(doc_id: str = "fare_classic", section: str = "4.2") -> RetrievedChunk:
    return RetrievedChunk(
        doc_id=doc_id,
        section_number=section,
        heading="Amount of the Refund",
        content="  70% of the fare is refunded.  ",
        context_prefix=f"Conditions of Carriage: Classic Fare > {section} Amount of the Refund",
        score=0.7,
    )


CHUNKS = [chunk("fare_classic", "4.2"), chunk("special_grace_window", "5.1")]


def rule_answer(cited: list[tuple[str, str]], found: bool = True) -> RuleAnswer:
    return RuleAnswer(
        rules_applied="Section 4.2 sets the refund amount.",
        answer="You get 70% back [fare_classic §4.2].",
        cited_sections=[CitedSection(doc_id=d, section_number=s) for d, s in cited],
        found=found,
    )


class FakeMessages:
    def __init__(self, response: Any = None, error: Exception | None = None) -> None:  # noqa: ANN401
        self.response = response
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:  # noqa: ANN401
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.response


def fake_client(messages: FakeMessages) -> anthropic.Anthropic:
    return cast(anthropic.Anthropic, SimpleNamespace(messages=messages))


def response(
    answer: RuleAnswer | str | None,
    stop_reason: str = "end_turn",
    category: str | None = None,
    usage: Usage = USAGE,
) -> SimpleNamespace:
    """A Message-like response whose text is the answer as JSON (or the given raw text)."""
    text = answer.model_dump_json() if isinstance(answer, RuleAnswer) else (answer or "")
    content = [SimpleNamespace(type="text", text=text)] if text else []
    details = SimpleNamespace(category=category) if stop_reason == "refusal" else None
    return SimpleNamespace(
        content=content, stop_reason=stop_reason, stop_details=details, usage=usage
    )


def run(messages: FakeMessages) -> Any:  # noqa: ANN401
    return answer_from_chunks(
        QUESTION, FareFamily.CLASSIC, CHUNKS, fake_client(messages), system="system prompt"
    )


def test_prompt_file_exists_and_mentions_the_tags() -> None:
    text = PROMPT_PATH.read_text(encoding="utf-8")
    assert "<rules>" in text
    assert "found" in text


def test_format_rule_puts_attributes_and_strips_content() -> None:
    assert format_rule(chunk()) == (
        '<rule doc_id="fare_classic" section="4.2" '
        'title="Conditions of Carriage: Classic Fare &gt; 4.2 Amount of the Refund">\n'
        "70% of the fare is refunded.\n</rule>"
    )


def test_build_user_content_wraps_rules_and_question() -> None:
    content = build_user_content(QUESTION, FareFamily.CLASSIC, CHUNKS)

    assert content.startswith('<rules>\n<rule doc_id="fare_classic"')
    assert content.count("<rule ") == 2
    assert content.endswith(f"<question>\nFare family: Classic\n{QUESTION}\n</question>")


def test_build_user_content_without_family() -> None:
    assert "Fare family: unknown" in build_user_content(QUESTION, None, CHUNKS)


@pytest.mark.parametrize("raw", ["4.2", " 4.2 ", "§4.2", "§ 4.2.", "4.2."])
def test_normalize_section(raw: str) -> None:
    assert normalize_section(raw) == "4.2"


def test_find_invalid_citations_ignores_cosmetic_differences() -> None:
    cited = [
        CitedSection(doc_id="fare_classic", section_number="§4.2"),
        CitedSection(doc_id="fare_classic", section_number="4.3"),
        CitedSection(doc_id="fare_flex", section_number="4.2"),
    ]

    assert find_invalid_citations(cited, CHUNKS) == cited[1:]


@pytest.mark.parametrize(
    ("cited", "found", "invalid", "expected"),
    [
        ([("fare_classic", "4.2")], True, False, AnswerStatus.ANSWERED),
        ([], False, False, AnswerStatus.NOT_FOUND),
        ([("fare_classic", "4.2")], False, False, AnswerStatus.NOT_FOUND),
        ([], True, False, AnswerStatus.INVALID_CITATION),
        ([("fare_classic", "9.9")], True, True, AnswerStatus.INVALID_CITATION),
        ([("fare_classic", "9.9")], False, True, AnswerStatus.INVALID_CITATION),
    ],
)
def test_decide_status(
    cited: list[tuple[str, str]], found: bool, invalid: bool, expected: AnswerStatus
) -> None:
    answer = rule_answer(cited, found)
    bad = answer.cited_sections if invalid else []

    assert decide_status(answer, bad) is expected


def test_answer_with_valid_citations() -> None:
    messages = FakeMessages(response(rule_answer([("fare_classic", "4.2")])))

    result = run(messages)

    assert result.status is AnswerStatus.ANSWERED
    assert result.invalid_citations == []
    assert result.chunks == CHUNKS
    assert result.input_tokens == 2_000
    assert result.cost_usd is not None and result.cost_usd > 0
    assert result.latency_ms >= 0
    call = messages.calls[0]
    assert call["model"] == "claude-sonnet-5-5"
    assert call["output_config"] == {
        "effort": Effort.HIGH.value,
        "format": {"type": "json_schema", "schema": answer_schema()},
    }
    assert result.stop_reason == "end_turn"
    assert result.raw_text is None
    assert call["system"] == "system prompt"
    assert "<rules>" in call["messages"][0]["content"]


def test_citation_outside_retrieved_chunks_is_flagged_and_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    messages = FakeMessages(response(rule_answer([("fare_classic", "4.2"), ("fare_flex", "3.2")])))

    with caplog.at_level(logging.WARNING, logger=answer_module.__name__):
        result = run(messages)

    assert result.status is AnswerStatus.INVALID_CITATION
    assert result.invalid_citations == [CitedSection(doc_id="fare_flex", section_number="3.2")]
    assert "fare_flex §3.2" in caplog.text


def test_not_found_answer() -> None:
    result = run(FakeMessages(response(rule_answer([], found=False))))

    assert result.status is AnswerStatus.NOT_FOUND
    assert result.rule_answer.found is False


def test_schema_has_rules_applied_and_no_reasoning_field() -> None:
    schema = answer_schema()

    assert "rules_applied" in schema["properties"]
    assert "reasoning" not in schema["properties"]
    assert schema["additionalProperties"] is False


def test_refusal_keeps_usage_category_and_partial_text(caplog: pytest.LogCaptureFixture) -> None:
    reply = response('{"rules_applied": "Sec', stop_reason="refusal", category="general_harms")

    with caplog.at_level(logging.WARNING, logger=answer_module.__name__):
        result = run(FakeMessages(reply))

    assert result.status is AnswerStatus.REFUSAL
    assert result.rule_answer.found is False
    assert result.output_tokens == 300
    assert result.refusal_category == "general_harms"
    assert result.raw_text == '{"rules_applied": "Sec'
    assert "general_harms" in caplog.text


def test_refusal_without_category_or_text() -> None:
    result = run(FakeMessages(response(None, stop_reason="refusal")))

    assert result.status is AnswerStatus.REFUSAL
    assert result.refusal_category is None
    assert result.raw_text is None


def test_truncated_answer_is_a_parse_error_with_usage_and_text() -> None:
    truncated = rule_answer([("fare_classic", "4.2")]).model_dump_json()[:40]

    result = run(FakeMessages(response(truncated, stop_reason="max_tokens")))

    assert result.status is AnswerStatus.PARSE_ERROR
    assert result.stop_reason == "max_tokens"
    assert result.raw_text == truncated
    assert "max_tokens" in result.rule_answer.answer
    assert result.cost_usd is not None and result.cost_usd > 0


def test_api_error_becomes_llm_error() -> None:
    error = anthropic.APIConnectionError(request=cast(Any, SimpleNamespace()))

    with pytest.raises(LLMError, match="Could not connect"):
        run(FakeMessages(error=error))


def test_to_fare_family() -> None:
    assert to_fare_family("Classic") is FareFamily.CLASSIC
    assert to_fare_family(FareFamily.FLEX) is FareFamily.FLEX
    assert to_fare_family(None) is None
    with pytest.raises(ValueError, match="Unknown fare family"):
        to_fare_family("Gold")


def test_answer_policy_question_uses_winning_retrieval(monkeypatch: pytest.MonkeyPatch) -> None:
    searches: list[dict[str, Any]] = []

    def fake_search(query: str, fare_family: str | None, **kwargs: Any) -> list[RetrievedChunk]:  # noqa: ANN401
        searches.append({"query": query, "fare_family": fare_family, **kwargs})
        return CHUNKS

    monkeypatch.setattr(answer_module, "search_rules", fake_search)
    messages = FakeMessages(response(rule_answer([("fare_classic", "4.2")])))

    result = answer_policy_question(QUESTION, "Classic", client=fake_client(messages))

    assert searches[0]["fare_family"] == "Classic"
    assert searches[0]["k"] == 5
    assert searches[0]["strategy"] == "section"
    assert result.status is AnswerStatus.ANSWERED
    assert result.retrieval_ms >= 0


def test_answer_policy_question_without_chunks_does_not_call_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(answer_module, "search_rules", lambda *args, **kwargs: [])
    messages = FakeMessages()

    with pytest.raises(NoChunksError, match="faredesk ingest"):
        answer_policy_question(QUESTION, "Classic", client=fake_client(messages))
    assert messages.calls == []


def test_unknown_model_fails_before_retrieval(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: Any, **kwargs: Any) -> list[RetrievedChunk]:  # noqa: ANN401
        raise AssertionError("search must not run")

    monkeypatch.setattr(answer_module, "search_rules", fail)

    with pytest.raises(ValueError, match="No price"):
        answer_policy_question(QUESTION, "Classic", model="gpt-x", client=cast(Any, None))


def test_prompt_path_points_to_repository_prompts() -> None:
    assert PROMPT_PATH.parent.name == "prompts"
    assert PROMPT_PATH.parent.parent == Path(__file__).resolve().parents[1]


def test_answer_reports_cache_tokens() -> None:
    usage = Usage(
        input_tokens=50,
        output_tokens=300,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=9_000,
    )
    reply = response(rule_answer([("fare_classic", "4.2")]), usage=usage)

    result = run(FakeMessages(reply))

    assert result.cache_read_input_tokens == 9_000
    assert result.cache_creation_input_tokens == 0
