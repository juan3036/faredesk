"""The pipeline and its command with a scripted client: no API, no database, no embedding model."""

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import anthropic
import psycopg
import pytest
from typer.testing import CliRunner

from faredesk import cli
from faredesk.agent.loop import FALLBACK_REPLIES
from faredesk.agent.tools import ToolServerError
from faredesk.llm import LLMError
from faredesk.pipeline import PipelineResult, propose
from faredesk.policy.penalty import Decision
from faredesk.triage.messages import MessageNotFoundError
from faredesk.triage.models import TicketTriage
from test_agent_loop import GET_BOOKING, SUBMIT, ScriptedMessages, calls, text
from test_agent_tools import make_registry
from test_triage_classify import MESSAGE, USAGE, valid_triage

# 1000 * 0.10 + 200 * 0.50 = 200 per million.
TRIAGE_COST = Decimal("0.0002")
NEEDS_HUMAN: dict[str, Any] = {
    "needs_human": True,
    "escalation_category": "medical",
    "needs_human_reason": "Medical reason.",
}


class PipelineMessages(ScriptedMessages):
    """Answers parse() with a fixed triage and create() with the agent's script."""

    def __init__(self, triage: TicketTriage, *script: Any) -> None:  # noqa: ANN401
        super().__init__(*script)
        self.triage = triage
        self.triage_requests: list[dict[str, Any]] = []

    def parse(self, **kwargs: Any) -> Any:  # noqa: ANN401
        self.triage_requests.append(kwargs)
        return SimpleNamespace(parsed_output=self.triage, stop_reason="end_turn", usage=USAGE)


def triage_with(**changes: Any) -> TicketTriage:  # noqa: ANN401
    return TicketTriage.model_validate(valid_triage().model_dump() | changes)


def run(messages: ScriptedMessages, tmp_path: Path, message_id: str = MESSAGE.id) -> PipelineResult:
    path = tmp_path / "messages.jsonl"
    path.write_text(MESSAGE.model_dump_json() + "\n", encoding="utf-8")
    return propose(
        message_id,
        path=path,
        client=cast(anthropic.Anthropic, SimpleNamespace(messages=messages)),
        registry=make_registry(),
        runs_dir=tmp_path / "runs",
    )


def test_runs_the_agent_and_adds_up_both_steps(tmp_path: Path) -> None:
    messages = PipelineMessages(valid_triage(), calls(GET_BOOKING), calls(SUBMIT))

    result = run(messages, tmp_path)

    assert result.agent is not None
    assert result.proposal == result.agent.proposal
    assert result.proposal.decision == Decision.APPROVE
    assert result.turns == 2
    assert result.tools_used == ["get_booking", "submit_proposal"]
    # The agent's two turns cost 0.006; see test_agent_loop.
    assert result.cost_usd == TRIAGE_COST + Decimal("0.006")


def test_latency_is_the_sum_of_both_steps(tmp_path: Path) -> None:
    result = run(PipelineMessages(valid_triage(), calls(SUBMIT)), tmp_path)
    assert result.agent is not None

    timed = result.model_copy(
        update={
            "triage": result.triage.model_copy(update={"latency_ms": 300}),
            "agent": result.agent.model_copy(update={"latency_ms": 4_000}),
        }
    )

    assert timed.latency_ms == 4_300


def test_triage_uses_the_settings_of_adr_0002(tmp_path: Path) -> None:
    messages = PipelineMessages(valid_triage(), calls(SUBMIT))

    run(messages, tmp_path)

    [request] = messages.triage_requests
    assert request["model"] == "claude-haiku-5-5"
    assert request["output_config"] == {"effort": "low"}
    assert "<examples>" in request["system"]


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"request_type": "other"}, "no change, refund or baggage request"),
        (NEEDS_HUMAN, "Medical reason."),
        (NEEDS_HUMAN | {"request_type": "other"}, "Medical reason."),
    ],
)
def test_escalates_without_calling_the_agent(
    changes: dict[str, Any], reason: str, tmp_path: Path
) -> None:
    messages = PipelineMessages(triage_with(**changes))

    result = run(messages, tmp_path)

    assert messages.requests == []
    assert not (tmp_path / "runs").exists()
    assert result.agent is None
    assert result.proposal.decision == Decision.ESCALATE
    assert result.proposal.customer_reply == FALLBACK_REPLIES["en"]
    assert reason in result.proposal.internal_notes
    assert result.turns == 0
    assert result.tools_used == []
    assert result.cost_usd == TRIAGE_COST
    assert result.latency_ms == result.triage.latency_ms


def test_unknown_triage_cost_makes_the_total_unknown(tmp_path: Path) -> None:
    result = run(PipelineMessages(triage_with(**NEEDS_HUMAN)), tmp_path)

    unknown = result.model_copy(
        update={"triage": result.triage.model_copy(update={"cost_usd": None})}
    )

    assert unknown.cost_usd is None
    assert "Total cost: unknown" in cli.format_proposal(unknown)


def test_unknown_message_makes_no_request(tmp_path: Path) -> None:
    messages = PipelineMessages(valid_triage())

    with pytest.raises(MessageNotFoundError):
        run(messages, tmp_path, message_id="msg-999")

    assert messages.triage_requests == []


# --- Command -------------------------------------------------------------------------------


def invoke(monkeypatch: pytest.MonkeyPatch, outcome: PipelineResult | Exception) -> Any:  # noqa: ANN401
    def fake_propose(message_id: str, *, path: Path) -> PipelineResult:
        assert message_id == MESSAGE.id
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(cli, "propose_resolution", fake_propose)
    return CliRunner().invoke(cli.app, ["propose", "--id", MESSAGE.id])


def test_command_prints_the_proposal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = run(PipelineMessages(valid_triage(), calls(GET_BOOKING), calls(SUBMIT)), tmp_path)

    output = invoke(monkeypatch, result)

    assert output.exit_code == 0
    assert output.stdout.splitlines() == [
        "Type: change",
        "Decision: approve",
        "Refund amount: USD 170.10",
        "Change fee: USD 0.00",
        "Citations: fare_classic §4.2",
        "",
        "Draft reply:",
        "Hola Ana, su reembolso fue aprobado.",
        "",
        "Turns: 2",
        "Tools used: get_booking, submit_proposal",
        "Total cost: $0.006200",
    ]


def test_command_prints_an_escalation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    output = invoke(monkeypatch, run(PipelineMessages(triage_with(**NEEDS_HUMAN)), tmp_path))

    assert output.exit_code == 0
    assert "Decision: escalate\nRefund amount: n/a\nChange fee: n/a\n" in output.stdout
    assert "Citations: none" in output.stdout
    assert "Turns: 0\nTools used: none" in output.stdout


def test_command_warns_when_the_agent_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = run(PipelineMessages(valid_triage(), text(), text()), tmp_path)

    output = invoke(monkeypatch, result)

    assert output.exit_code == 0
    assert "no_proposal" in output.stderr


@pytest.mark.parametrize(
    "error",
    [
        MessageNotFoundError("No message."),
        LLMError("API error."),
        psycopg.OperationalError("Database is down."),
        ToolServerError("MCP server is down."),
    ],
)
def test_command_reports_errors(error: Exception, monkeypatch: pytest.MonkeyPatch) -> None:
    output = invoke(monkeypatch, error)

    assert output.exit_code == 1
    assert str(error) in output.stderr
