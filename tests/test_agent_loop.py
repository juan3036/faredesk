"""The agent loop with a scripted client: no API, no database and no embedding model."""

import copy
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import anthropic
import httpx2
import pytest
from anthropic.types import Message

from faredesk.agent.loop import (
    MAX_TURNS,
    MODEL,
    REMINDER,
    AgentFailure,
    AgentResult,
    run_agent,
)
from faredesk.llm import LLMError
from faredesk.policy.penalty import Decision
from test_agent_tools import make_registry, proposal_input
from test_triage_classify import MESSAGE, valid_triage

GET_BOOKING = ("get_booking", {"pnr": "ABC234"})
SUBMIT = ("submit_proposal", proposal_input())


def response(stop_reason: str, content: list[dict[str, Any]]) -> Message:
    return Message.model_validate(
        {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": MODEL,
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {
                "input_tokens": 100,
                "output_tokens": 10,
                "cache_creation_input_tokens": 1_000,
                "cache_read_input_tokens": 2_000,
            },
        }
    )


def calls(*tool_calls: tuple[str, dict[str, Any]]) -> Message:
    """A response that calls the tools, with ids call_0, call_1..."""
    return response(
        "tool_use",
        [
            {"type": "tool_use", "id": f"call_{i}", "name": name, "input": tool_input}
            for i, (name, tool_input) in enumerate(tool_calls)
        ],
    )


def text(stop_reason: str = "end_turn") -> Message:
    return response(stop_reason, [{"type": "text", "text": "Done."}])


class ScriptedMessages:
    """Stands in for client.messages: returns the responses in order and records the requests."""

    def __init__(self, *script: Message | Exception) -> None:
        self.script = list(script)
        self.requests: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Message:  # noqa: ANN401
        # The loop keeps appending to the same list, so record it as it was sent.
        self.requests.append(kwargs | {"messages": copy.copy(kwargs["messages"])})
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def run(messages: ScriptedMessages, runs_dir: Path) -> AgentResult:
    client = cast(anthropic.Anthropic, SimpleNamespace(messages=messages))
    return run_agent(
        MESSAGE, valid_triage(), client=client, registry=make_registry(), runs_dir=runs_dir
    )


def test_tool_call_then_proposal(tmp_path: Path) -> None:
    messages = ScriptedMessages(calls(GET_BOOKING), calls(SUBMIT))

    result = run(messages, tmp_path)

    assert result.proposal.decision == Decision.APPROVE
    assert result.failure is None
    assert result.turns == 2
    assert result.tools_used == ["get_booking", "submit_proposal"]
    assert result.latency_ms >= 0
    assert result.usage.input_tokens == 200
    assert result.usage.output_tokens == 20
    assert result.usage.cache_creation_input_tokens == 2_000
    assert result.usage.cache_read_input_tokens == 4_000
    # Per turn: 100 * 2.00 + 10 * 10.00 + 1000 * 2.50 + 2000 * 0.10 = 3000 per million.
    assert result.usage.cost_usd == Decimal("0.006")


def test_request_parameters_and_first_message(tmp_path: Path) -> None:
    messages = ScriptedMessages(calls(SUBMIT))

    run(messages, tmp_path)

    request = messages.requests[0]
    assert request["model"] == "claude-sonnet-5-5"
    assert request["tool_choice"] == {"type": "auto"}
    assert request["tools"] == make_registry().definitions()
    assert "2026-12-15" in request["system"]
    assert "{today}" not in request["system"]
    [first] = request["messages"]
    triage_json = first["content"].split("<triage>\n")[1].split("\n</triage>")[0]
    assert json.loads(triage_json) == valid_triage().model_dump(mode="json")
    assert f"<customer_message>\n{MESSAGE.text}\n</customer_message>" in first["content"]


def test_all_results_go_back_in_one_user_message(tmp_path: Path) -> None:
    missing = ("get_booking", {"pnr": "ZZZ999"})
    first = calls(GET_BOOKING, missing)
    messages = ScriptedMessages(first, calls(SUBMIT))

    run(messages, tmp_path)

    _, assistant, user = messages.requests[1]["messages"]
    assert assistant == {"role": "assistant", "content": first.content}
    assert user["role"] == "user"
    assert [(r["tool_use_id"], r["is_error"]) for r in user["content"]] == [
        ("call_0", False),
        ("call_1", True),
    ]


def test_invalid_proposal_is_returned_to_the_model(tmp_path: Path) -> None:
    invalid = ("submit_proposal", proposal_input(rule_citations=[]))
    messages = ScriptedMessages(calls(invalid), calls(SUBMIT))

    result = run(messages, tmp_path)

    [tool_result] = messages.requests[1]["messages"][-1]["content"]
    assert tool_result["is_error"] is True
    assert "at least one section" in tool_result["content"]
    assert result.failure is None
    assert result.turns == 2


def test_end_turn_gets_one_reminder(tmp_path: Path) -> None:
    messages = ScriptedMessages(text(), calls(SUBMIT))

    result = run(messages, tmp_path)

    assert messages.requests[1]["messages"][-1] == {"role": "user", "content": REMINDER}
    assert result.failure is None


def test_second_end_turn_escalates(tmp_path: Path) -> None:
    result = run(ScriptedMessages(text(), calls(GET_BOOKING), text()), tmp_path)

    assert result.proposal.decision == Decision.ESCALATE
    assert result.failure == AgentFailure.NO_PROPOSAL
    assert result.turns == 3


def test_empty_response_is_not_sent_back(tmp_path: Path) -> None:
    messages = ScriptedMessages(response("end_turn", []), calls(SUBMIT))

    run(messages, tmp_path)

    assert [m["role"] for m in messages.requests[1]["messages"]] == ["user", "user"]


def test_turn_limit_escalates(tmp_path: Path) -> None:
    messages = ScriptedMessages(*[calls(GET_BOOKING)] * (MAX_TURNS + 1))

    result = run(messages, tmp_path)

    assert len(messages.requests) == MAX_TURNS == 8
    assert result.turns == 8
    assert result.proposal.decision == Decision.ESCALATE
    assert result.proposal.refund_amount is None
    assert result.failure == AgentFailure.TURN_LIMIT


@pytest.mark.parametrize("stop_reason", ["max_tokens", "refusal"])
def test_other_stops_escalate_without_running_tools(stop_reason: str, tmp_path: Path) -> None:
    cut_off = calls(SUBMIT).model_copy(update={"stop_reason": stop_reason})

    result = run(ScriptedMessages(cut_off), tmp_path)

    assert result.failure == AgentFailure.STOPPED
    assert result.stop_reason == stop_reason
    assert result.tools_used == []
    assert result.proposal.decision == Decision.ESCALATE


def test_transcript_has_every_event(tmp_path: Path) -> None:
    result = run(ScriptedMessages(calls(GET_BOOKING), calls(SUBMIT)), tmp_path)

    assert [result.transcript_path] == list(tmp_path.iterdir())
    assert result.transcript_path.name.endswith(f"_{MESSAGE.id}.jsonl")
    lines = result.transcript_path.read_text(encoding="utf-8").splitlines()
    events = [json.loads(line) for line in lines]
    assert [e["event"] for e in events] == [
        "start",
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
        "result",
    ]
    assert AgentResult.model_validate(events[-1]["result"]) == result


def test_api_error_is_raised_and_keeps_the_transcript(tmp_path: Path) -> None:
    error = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://example.com"))

    with pytest.raises(LLMError):
        run(ScriptedMessages(calls(GET_BOOKING), error), tmp_path)

    [path] = tmp_path.iterdir()
    events = [json.loads(line)["event"] for line in path.read_text(encoding="utf-8").splitlines()]
    assert events == ["start", "user", "assistant", "user"]
