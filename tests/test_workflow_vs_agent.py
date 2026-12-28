from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from faredesk.agent.loop import AgentFailure, AgentResult, TokenUsage
from faredesk.agent.tools import Proposal
from faredesk.cli import app
from faredesk.llm import Effort, LLMError
from faredesk.policy.penalty import Decision, PenaltyRequest, RequestType, calculate_penalty
from faredesk.reference import REFERENCE_NOW
from faredesk.seed import load_bookings
from faredesk.triage.classify import PromptVersion, TriageResult
from faredesk.triage.messages import CustomerMessage, load_messages
from faredesk.triage.models import TicketTriage
from test_agent_tools import proposal_input
from test_triage_classify import MESSAGE, valid_triage
from workflow_vs_agent import (
    CSV_FILENAME,
    REPORT_FILENAME,
    Case,
    Row,
    Variant,
    has_manual_review,
    load_cases,
    pair_messages,
    read_csv,
    render_markdown,
    run_eval,
    write_csv,
)

CASE = Case(
    id=MESSAGE.id,
    expected_decision=Decision.APPROVE,
    expected_refund=Decimal("170.10"),
    expected_charge=Decimal("0.00"),
    rules=["R07"],
    reason="Simple.",
)


def agent_result(failure: AgentFailure | None = None, turns: int = 1) -> AgentResult:
    return AgentResult(
        message_id=MESSAGE.id,
        proposal=Proposal.model_validate(proposal_input()),
        turns=turns,
        tools_used=["get_booking"],
        usage=TokenUsage(cost_usd=Decimal("0.02")),
        latency_ms=2_000,
        stop_reason="end_turn",
        failure=failure,
        transcript_path=Path("runs/x.jsonl"),
    )


def make_row(failure: AgentFailure | None = None, variant: Variant = Variant.FIXED) -> Row:
    return Row.build(CASE, MESSAGE, valid_triage(), variant, agent_result(failure))


# --- Set file ------------------------------------------------------------------------------


def test_set_has_five_known_messages() -> None:
    pairs = pair_messages(load_cases(), load_messages())

    assert len(pairs) == 5
    assert {message.expected_type for _, message in pairs} == {"change", "refund", "baggage"}


def test_expected_outcomes_agree_with_the_penalty_rules() -> None:
    """The set is worked out by hand; every rule calculate_penalty covers is cross-checked."""
    bookings = {b.pnr: b for b in load_bookings(Path("data/bookings.jsonl"))}
    checked = 0
    for case, message in pair_messages(load_cases(), load_messages()):
        if message.expected_type not in tuple(RequestType):
            continue
        request = PenaltyRequest(request_type=RequestType(message.expected_type))
        result = calculate_penalty(bookings[message.pnr], request, REFERENCE_NOW)
        assert result.rule_id.value == case.rules[0]
        if len(case.rules) == 1:
            assert result.decision == case.expected_decision
            assert result.refund_amount == case.expected_refund
            assert result.change_fee == case.expected_charge
        checked += 1
    assert checked == 4


def test_unknown_message_is_an_error() -> None:
    with pytest.raises(ValueError, match="msg-001"):
        pair_messages([CASE], {})


# --- Rows ----------------------------------------------------------------------------------


def test_decision_matches_needs_the_amounts() -> None:
    row = make_row()

    assert row.decision_matches
    assert not row.model_copy(update={"refund_amount": Decimal("100")}).decision_matches


def test_fallback_escalation_does_not_match() -> None:
    escalated = {
        "expected_decision": Decision.ESCALATE,
        "expected_refund": None,
        "expected_charge": None,
        "decision": Decision.ESCALATE,
        "refund_amount": None,
        "change_fee": None,
    }

    assert make_row().model_copy(update=escalated).decision_matches
    assert not make_row(AgentFailure.STOPPED).model_copy(update=escalated).decision_matches


def test_cost_is_unknown_after_an_invalid_output() -> None:
    assert make_row(AgentFailure.INVALID_OUTPUT).cost_usd is None
    assert make_row(AgentFailure.STOPPED).cost_usd == Decimal("0.02")


def test_run_eval_keeps_going_after_a_failed_request() -> None:
    def fail(message: CustomerMessage, triage: TicketTriage) -> AgentResult:
        raise LLMError("boom")

    triage = TriageResult(
        message_id=MESSAGE.id,
        triage=valid_triage(),
        model="claude-haiku-5-5",
        effort=Effort.LOW,
        prompt_version=PromptVersion.V2,
        input_tokens=1,
        output_tokens=1,
        cost_usd=Decimal(0),
        latency_ms=1,
    )
    runners = {Variant.FIXED: fail, Variant.AGENT: lambda message, triage: agent_result(turns=3)}

    fixed, agent = run_eval([(CASE, MESSAGE)], {MESSAGE.id: triage}, runners)

    assert (fixed.error, fixed.decision, fixed.decision_matches) == ("boom", None, False)
    assert agent.model_calls == 3


# --- CSV and report ------------------------------------------------------------------------


def test_csv_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "rows.csv"
    rows = [make_row(), make_row(AgentFailure.INVALID_OUTPUT, Variant.AGENT)]

    write_csv(rows, path)

    assert read_csv(path) == rows
    assert not has_manual_review(path)


def test_report_counts_the_manual_review() -> None:
    reviewed = make_row().model_copy(update={"manual_correct": "no", "manual_notes": "Rude."})

    report = render_markdown([reviewed, make_row(variant=Variant.AGENT)], {}, "m", "high")

    assert "| fixed | 1/1 | 0/1 | $0.0200 |" in report
    assert "| agent | 1/1 | pending | $0.0200 |" in report
    assert "(fixed): Rude." in report


def test_cli_rebuilds_the_report_and_protects_the_review(tmp_path: Path) -> None:
    text = "Yes "
    write_csv([make_row()], tmp_path / CSV_FILENAME)
    content = (tmp_path / CSV_FILENAME).read_text(encoding="utf-8")
    (tmp_path / CSV_FILENAME).write_text(content.rstrip("\r\n,") + f",{text},\r\n", "utf-8")
    runner = CliRunner()

    report = runner.invoke(
        app, ["workflow-vs-agent", "--report-only", "--results-dir", str(tmp_path)]
    )
    new_run = runner.invoke(app, ["workflow-vs-agent", "--results-dir", str(tmp_path)])

    assert report.exit_code == 0, report.output
    assert "| fixed | 1/1 | 1/1 |" in (tmp_path / REPORT_FILENAME).read_text(encoding="utf-8")
    assert new_run.exit_code == 1
    assert "--force" in new_run.output
