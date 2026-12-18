import asyncio
import re
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import anthropic
import pytest
from anthropic.types import Usage

from faredesk.llm import Effort
from faredesk.reference import REFERENCE_NOW
from faredesk.triage.classify import (
    PromptVersion,
    aclassify,
    build_user_content,
    classify,
    fallback_triage,
    load_system_prompt,
    prompt_path,
)
from faredesk.triage.messages import CustomerMessage, MessageNotFoundError, load_message
from faredesk.triage.models import TicketTriage

MESSAGE = CustomerMessage(
    id="msg-001",
    pnr="ABC234",
    channel="email",
    language="en",
    text="Please move booking ABC234 to 20 January.",
    expected_type="change",
)
USAGE = Usage(input_tokens=1_000, output_tokens=200)


def valid_triage() -> TicketTriage:
    return TicketTriage(
        reasoning="The customer asks to move booking ABC234.",
        pnr="ABC234",
        passenger_name=None,
        origin=None,
        destination=None,
        current_flight_date=None,
        requested_date=date(2027, 1, 20),
        request_type="change",
        secondary_type=None,
        at_airport=False,
        summary="Wants to move booking ABC234 to 20 January 2027.",
        needs_human=False,
        escalation_category=None,
        needs_human_reason=None,
        suspicious_instructions=False,
    )


class FakeMessages:
    """Stands in for client.messages: returns a fixed response or raises a fixed error."""

    def __init__(self, response: Any = None, error: Exception | None = None) -> None:  # noqa: ANN401
        self.response = response
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def parse(self, **kwargs: Any) -> Any:  # noqa: ANN401
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.response


def fake_client(messages: FakeMessages) -> anthropic.Anthropic:
    return cast(anthropic.Anthropic, SimpleNamespace(messages=messages))


def run(messages: FakeMessages, prompt_version: PromptVersion = PromptVersion.V1) -> Any:  # noqa: ANN401
    return classify(
        MESSAGE,
        model="claude-haiku-5-5",
        effort=Effort.LOW,
        client=fake_client(messages),
        today=date(2026, 12, 18),
        prompt_version=prompt_version,
    )


@pytest.mark.parametrize("version", list(PromptVersion))
def test_prompt_file_has_today_placeholder(version: PromptVersion) -> None:
    prompt = load_system_prompt(date(2026, 12, 18), prompt_path(version))

    assert "2026-12-18" in prompt
    assert "{today}" not in prompt


def test_prompt_path_uses_version(tmp_path: Path) -> None:
    assert prompt_path(PromptVersion.V2, tmp_path) == tmp_path / "triage_v2.md"


def test_only_v2_has_examples() -> None:
    v1 = prompt_path(PromptVersion.V1).read_text(encoding="utf-8")
    v2 = prompt_path(PromptVersion.V2).read_text(encoding="utf-8")

    assert "<examples>" not in v1
    assert "<examples>" in v2


def test_v2_examples_match_triage_schema() -> None:
    prompt = prompt_path(PromptVersion.V2).read_text(encoding="utf-8")
    outputs = re.findall(r"<triage>\n(.*?)\n</triage>", prompt, flags=re.DOTALL)

    assert len(outputs) == 3
    for output in outputs:
        TicketTriage.model_validate_json(output)


def test_prompt_without_placeholder_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "triage.md"
    path.write_text("No date here.", encoding="utf-8")

    with pytest.raises(ValueError, match="today"):
        load_system_prompt(date(2026, 12, 18), path)


def test_user_content_wraps_text_in_tags() -> None:
    content = build_user_content(MESSAGE)

    assert content.startswith("<customer_message>\n")
    assert content.endswith("\n</customer_message>")
    assert MESSAGE.text in content


def test_fallback_triage_needs_human() -> None:
    triage = fallback_triage("test reason.")

    assert triage.needs_human is True
    assert triage.request_type == "other"
    assert "test reason." in (triage.needs_human_reason or "")


def test_classify_success() -> None:
    response = SimpleNamespace(stop_reason="end_turn", parsed_output=valid_triage(), usage=USAGE)
    messages = FakeMessages(response=response)

    result = run(messages)

    assert result.failure is None
    assert result.triage == valid_triage()
    assert result.input_tokens == 1_000
    assert result.output_tokens == 200
    assert result.cost_usd is not None and result.cost_usd > 0
    call = messages.calls[0]
    assert call["output_format"] is TicketTriage
    assert call["output_config"] == {"effort": "low"}
    assert call["messages"][0]["content"] == build_user_content(MESSAGE)
    assert "2026-12-18" in call["system"]
    assert result.prompt_version is PromptVersion.V1


def test_classify_with_v2_sends_examples() -> None:
    response = SimpleNamespace(stop_reason="end_turn", parsed_output=valid_triage(), usage=USAGE)
    messages = FakeMessages(response=response)

    result = run(messages, PromptVersion.V2)

    assert result.prompt_version is PromptVersion.V2
    assert "<examples>" in messages.calls[0]["system"]


def test_classify_refusal_returns_fallback() -> None:
    response = SimpleNamespace(stop_reason="refusal", parsed_output=None, usage=USAGE)

    result = run(FakeMessages(response=response))

    assert result.failure == "refusal"
    assert result.triage.needs_human is True
    assert result.input_tokens == 1_000


def test_classify_missing_output_returns_fallback() -> None:
    response = SimpleNamespace(stop_reason="max_tokens", parsed_output=None, usage=USAGE)

    result = run(FakeMessages(response=response))

    assert result.failure == "parse_error"
    assert result.triage.needs_human is True


def test_classify_invalid_answer_returns_fallback() -> None:
    with pytest.raises(ValueError) as caught:
        TicketTriage.model_validate_json("{}")
    result = run(FakeMessages(error=caught.value))

    assert result.failure == "parse_error"
    assert result.triage.needs_human is True
    assert result.input_tokens is None
    assert result.cost_usd is None


def test_classify_rejects_unknown_model() -> None:
    with pytest.raises(ValueError, match="No price"):
        classify(MESSAGE, model="unknown", effort=Effort.LOW, client=fake_client(FakeMessages()))


def test_load_message(tmp_path: Path) -> None:
    path = tmp_path / "messages.jsonl"
    path.write_text(MESSAGE.model_dump_json() + "\n", encoding="utf-8")

    assert load_message("msg-001", path) == MESSAGE
    with pytest.raises(MessageNotFoundError):
        load_message("msg-999", path)


def test_classify_uses_reference_now_by_default() -> None:
    response = SimpleNamespace(stop_reason="end_turn", parsed_output=valid_triage(), usage=USAGE)
    messages = FakeMessages(response=response)

    classify(MESSAGE, model="claude-haiku-5-5", effort=Effort.LOW, client=fake_client(messages))

    assert REFERENCE_NOW.date().isoformat() in messages.calls[0]["system"]


class FakeAsyncMessages(FakeMessages):
    """Async version of FakeMessages."""

    async def aparse(self, **kwargs: Any) -> Any:  # noqa: ANN401
        return super().parse(**kwargs)


def test_aclassify_matches_classify() -> None:
    response = SimpleNamespace(stop_reason="end_turn", parsed_output=valid_triage(), usage=USAGE)
    sync_messages = FakeMessages(response=response)
    async_messages = FakeAsyncMessages(response=response)
    async_client = cast(
        anthropic.AsyncAnthropic,
        SimpleNamespace(messages=SimpleNamespace(parse=async_messages.aparse)),
    )

    expected = run(sync_messages, PromptVersion.V2)
    result = asyncio.run(
        aclassify(
            MESSAGE,
            model="claude-haiku-5-5",
            effort=Effort.LOW,
            client=async_client,
            today=date(2026, 12, 18),
            prompt_version=PromptVersion.V2,
        )
    )

    assert result.model_copy(update={"latency_ms": 0}) == expected.model_copy(
        update={"latency_ms": 0}
    )
    assert async_messages.calls == sync_messages.calls


def test_aclassify_invalid_answer_returns_fallback() -> None:
    with pytest.raises(ValueError) as caught:
        TicketTriage.model_validate_json("{}")
    async_messages = FakeAsyncMessages(error=caught.value)
    async_client = cast(
        anthropic.AsyncAnthropic,
        SimpleNamespace(messages=SimpleNamespace(parse=async_messages.aparse)),
    )

    result = asyncio.run(
        aclassify(MESSAGE, model="claude-haiku-5-5", effort=Effort.LOW, client=async_client)
    )

    assert result.failure == "parse_error"
    assert result.triage.needs_human is True
