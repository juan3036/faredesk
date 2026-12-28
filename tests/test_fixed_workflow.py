"""The fixed workflow with a fake client: no API, no database and no embedding model."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest
from anthropic.types import Usage
from pydantic import ValidationError

from faredesk.agent.fixed_workflow import penalty_input, run_fixed
from faredesk.agent.loop import AgentFailure, AgentResult
from faredesk.agent.tools import Proposal
from faredesk.booking import FareFamily
from faredesk.llm import LLMError
from faredesk.policy.penalty import Decision
from faredesk.triage.models import TicketTriage
from test_agent_tools import make_registry, proposal_input
from test_triage_classify import MESSAGE, FakeMessages, fake_client, valid_triage


class FakeResponse(SimpleNamespace):
    def model_dump(self, mode: str) -> dict[str, Any]:
        return {"stop_reason": self.stop_reason}


def answered(stop_reason: str = "end_turn", parsed: Proposal | None = None) -> FakeResponse:
    return FakeResponse(
        stop_reason=stop_reason,
        parsed_output=parsed,
        usage=Usage(input_tokens=1_000, output_tokens=200),
    )


def proposal() -> Proposal:
    return Proposal.model_validate(proposal_input())


def triage_with(**changes: Any) -> TicketTriage:  # noqa: ANN401
    return TicketTriage.model_validate(valid_triage().model_dump() | changes)


def run(
    messages: FakeMessages,
    runs_dir: Path,
    triage: TicketTriage | None = None,
    searches: list[tuple[str, FareFamily | None]] | None = None,
) -> AgentResult:
    return run_fixed(
        MESSAGE,
        triage or valid_triage(),
        client=fake_client(messages),
        registry=make_registry(searches=searches),
        runs_dir=runs_dir,
    )


def test_runs_every_step_and_calls_the_model_once(tmp_path: Path) -> None:
    messages = FakeMessages(answered(parsed=proposal()))
    searches: list[tuple[str, FareFamily | None]] = []

    result = run(messages, tmp_path, searches=searches)

    assert result.proposal == proposal()
    assert result.failure is None
    assert result.turns == len(messages.calls) == 1
    assert result.tools_used == ["get_booking", "search_fare_rules", "calculate_penalty"]
    # 1000 * 2.00 + 200 * 10.00 = 4000 per million.
    assert str(result.usage.cost_usd) == "0.004"
    [(question, family)] = searches
    assert question == valid_triage().summary
    assert family == FareFamily.CLASSIC


def test_request_has_the_results_and_the_message(tmp_path: Path) -> None:
    messages = FakeMessages(answered(parsed=proposal()))

    run(messages, tmp_path)

    [request] = messages.calls
    assert request["model"] == "claude-sonnet-5-5"
    assert request["output_format"] is Proposal
    assert "tools" not in request
    assert "2026-12-15" in request["system"]
    content = request["messages"][0]["content"]
    for tag in ("booking", "fare_rules", "penalty"):
        assert f'<{tag} status="ok">' in content
    assert f"<customer_message>\n{MESSAGE.text}\n</customer_message>" in content


@pytest.mark.parametrize(
    ("changes", "statuses", "tools"),
    [
        (
            {"pnr": None},
            {"booking": "skipped", "fare_rules": "ok", "penalty": "skipped"},
            ["search_fare_rules"],
        ),
        (
            {"pnr": "ZZZ999"},
            {"booking": "error", "fare_rules": "ok", "penalty": "error"},
            ["get_booking", "search_fare_rules", "calculate_penalty"],
        ),
        (
            {"request_type": "baggage"},
            {"booking": "ok", "fare_rules": "ok", "penalty": "skipped"},
            ["get_booking", "search_fare_rules"],
        ),
    ],
)
def test_missing_data_is_reported_to_the_model(
    changes: dict[str, Any], statuses: dict[str, str], tools: list[str], tmp_path: Path
) -> None:
    messages = FakeMessages(answered(parsed=proposal()))

    result = run(messages, tmp_path, triage_with(**changes))

    content = messages.calls[0]["messages"][0]["content"]
    for tag, status in statuses.items():
        assert f'<{tag} status="{status}">' in content
    assert result.tools_used == tools


def test_penalty_input_uses_the_date_only_for_a_change() -> None:
    change = penalty_input(valid_triage())
    refund = penalty_input(triage_with(request_type="refund"))

    assert change is not None and change["requested_new_date"] == valid_triage().requested_date
    assert refund is not None and refund["requested_new_date"] is None


def test_penalty_input_passes_the_medical_reason() -> None:
    triage = triage_with(
        needs_human=True, escalation_category="medical", needs_human_reason="Surgery."
    )

    tool_input = penalty_input(triage)

    assert tool_input is not None and tool_input["medical_reason"] is True


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_early_stop_escalates_and_keeps_the_cost(stop_reason: str, tmp_path: Path) -> None:
    result = run(FakeMessages(answered(stop_reason)), tmp_path)

    assert result.failure == AgentFailure.STOPPED
    assert result.stop_reason == stop_reason
    assert result.proposal.decision == Decision.ESCALATE
    assert result.usage.cost_usd > 0


def test_invalid_proposal_escalates(tmp_path: Path) -> None:
    with pytest.raises(ValidationError) as caught:
        Proposal.model_validate(proposal_input(rule_citations=[]))

    result = run(FakeMessages(error=caught.value), tmp_path)

    assert result.failure == AgentFailure.INVALID_OUTPUT
    assert result.proposal.decision == Decision.ESCALATE


def test_api_error_is_raised(tmp_path: Path) -> None:
    error = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://example.com"))

    with pytest.raises(LLMError):
        run(FakeMessages(error=error), tmp_path)


def test_transcript_is_saved(tmp_path: Path) -> None:
    result = run(FakeMessages(answered(parsed=proposal())), tmp_path)

    assert result.transcript_path.name.endswith(f"_{MESSAGE.id}_fixed.jsonl")
    lines = result.transcript_path.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["event"] for line in lines] == ["start", "user", "assistant", "result"]
