"""H3 eval: the fixed workflow (run_fixed) against the agent loop (run_agent).

Runs the messages of evals/workflow_vs_agent_set.jsonl through both variants with the same
triage, model and effort, and compares correct decisions, cost, latency and model calls.

A decision is checked twice. The automatic check compares the triage type with expected_type, and
the decision and amounts with the ones worked out by hand from docs/domain.md in the set file. The
manual review is done by a person in the CSV: fill in manual_correct (yes or no) and manual_notes,
then build the report again from the CSV, which makes no request.
"""

import csv
import statistics
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, field_validator

from faredesk.agent.loop import AgentFailure, AgentResult
from faredesk.llm import LLMError
from faredesk.policy.penalty import Decision
from faredesk.triage.classify import TriageResult
from faredesk.triage.messages import CustomerMessage, ExpectedType
from faredesk.triage.models import RequestType, TicketTriage

SET_PATH = Path("evals/workflow_vs_agent_set.jsonl")
RESULTS_DIR = Path("evals/results")
REPORT_FILENAME = "h3_workflow_vs_agent.md"
CSV_FILENAME = "h3_workflow_vs_agent.csv"


class Variant(StrEnum):
    FIXED = "fixed"
    AGENT = "agent"


# Resolves one triaged message with one variant; raises LLMError when the request fails.
RunFn = Callable[[CustomerMessage, TicketTriage], AgentResult]


class Case(BaseModel):
    """One line of the set file: a message id and its outcome according to docs/domain.md."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    expected_decision: Decision
    # None if and only if the case is escalated.
    expected_refund: Decimal | None
    expected_charge: Decimal | None
    rules: list[str]
    reason: str


class Row(BaseModel):
    """One message resolved by one variant: a row of the CSV, in column order."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    message_id: str
    variant: Variant
    expected_type: ExpectedType
    triage_type: RequestType
    expected_decision: Decision
    expected_refund: Decimal | None
    expected_charge: Decimal | None
    expected_rules: str
    # Empty when the request failed; see error.
    decision: Decision | None = None
    refund_amount: Decimal | None = None
    change_fee: Decimal | None = None
    citations: str | None = None
    failure: AgentFailure | None = None
    error: str | None = None
    # None when it is unknown: a failed request or an answer that parse() rejected.
    cost_usd: Decimal | None = None
    latency_ms: int | None = None
    model_calls: int | None = None
    tools_used: str | None = None
    customer_reply: str | None = None
    internal_notes: str | None = None
    # Filled in by a person.
    manual_correct: Literal["yes", "no"] | None = None
    manual_notes: str | None = None

    @field_validator("*", mode="before")
    @classmethod
    def empty_is_none(cls, value: Any) -> Any:  # noqa: ANN401  # raw CSV cell
        return None if value == "" else value

    @field_validator("manual_correct", mode="before")
    @classmethod
    def normalize_answer(cls, value: Any) -> Any:  # noqa: ANN401  # typed by a person
        return (value.strip().lower() or None) if isinstance(value, str) else value

    @property
    def type_matches(self) -> bool:
        return self.triage_type == self.expected_type

    @property
    def decision_matches(self) -> bool:
        """The decision and both amounts are the expected ones. A fallback escalation does not
        count: nobody decided the case."""
        return (
            self.failure is None
            and self.decision == self.expected_decision
            and self.refund_amount == self.expected_refund
            and self.change_fee == self.expected_charge
        )

    @classmethod
    def build(
        cls,
        case: Case,
        message: CustomerMessage,
        triage: TicketTriage,
        variant: Variant,
        result: AgentResult | None,
        error: str | None = None,
    ) -> Self:
        outcome: dict[str, Any] = {}
        if result is not None:
            proposal = result.proposal
            cost_known = result.failure != AgentFailure.INVALID_OUTPUT
            outcome = {
                "decision": proposal.decision,
                "refund_amount": proposal.refund_amount,
                "change_fee": proposal.change_fee,
                "citations": ", ".join(f"{c.doc_id} §{c.section}" for c in proposal.rule_citations),
                "failure": result.failure,
                "cost_usd": result.usage.cost_usd if cost_known else None,
                "latency_ms": result.latency_ms,
                "model_calls": result.turns,
                "tools_used": ", ".join(result.tools_used),
                "customer_reply": proposal.customer_reply,
                "internal_notes": proposal.internal_notes,
            }
        return cls(
            message_id=case.id,
            variant=variant,
            expected_type=message.expected_type,
            triage_type=triage.request_type,
            expected_decision=case.expected_decision,
            expected_refund=case.expected_refund,
            expected_charge=case.expected_charge,
            expected_rules=", ".join(case.rules),
            error=error,
            **outcome,
        )


def load_cases(path: Path = SET_PATH) -> list[Case]:
    """Read the set file. Raises ValidationError on a bad line."""
    with path.open(encoding="utf-8") as file:
        return [Case.model_validate_json(line) for line in file if line.strip()]


def pair_messages(
    cases: Sequence[Case], messages: Mapping[str, CustomerMessage]
) -> list[tuple[Case, CustomerMessage]]:
    """Each case with its message. Raises ValueError for an unknown id, before any request."""
    unknown = [case.id for case in cases if case.id not in messages]
    if unknown:
        raise ValueError(f"Unknown message ids in the set: {', '.join(unknown)}.")
    return [(case, messages[case.id]) for case in cases]


def run_eval(
    pairs: Sequence[tuple[Case, CustomerMessage]],
    triages: Mapping[str, TriageResult],
    runners: Mapping[Variant, RunFn],
    on_row: Callable[[Row], None] | None = None,
) -> list[Row]:
    """Every message with every variant, one at a time so that latencies are comparable.

    A failed request becomes a row with the error, so the runs already paid for are kept.
    """
    rows: list[Row] = []
    for case, message in pairs:
        triage = triages[case.id].triage
        for variant, run in runners.items():
            try:
                row = Row.build(case, message, triage, variant, run(message, triage))
            except LLMError as error:
                row = Row.build(case, message, triage, variant, None, str(error))
            rows.append(row)
            if on_row is not None:
                on_row(row)
    return rows


# --- CSV -----------------------------------------------------------------------------------


def write_csv(rows: Sequence[Row], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(Row.model_fields))
        writer.writeheader()
        writer.writerows(row.model_dump(mode="json") for row in rows)


def read_csv(path: Path) -> list[Row]:
    """Read the rows back, with the manual review. Raises ValidationError on a bad cell."""
    # utf-8-sig: spreadsheet programs may add a byte order mark when they save the file.
    with path.open(encoding="utf-8-sig", newline="") as file:
        return [Row.model_validate(record) for record in csv.DictReader(file)]


def has_manual_review(path: Path) -> bool:
    """Whether a new run would overwrite the work of a person."""
    if not path.exists():
        return False
    return any(row.manual_correct or row.manual_notes for row in read_csv(path))


# --- Report --------------------------------------------------------------------------------


def format_cost(cost: Decimal | None) -> str:
    return "unknown" if cost is None else f"${cost:.4f}"


def format_seconds(milliseconds: float | None) -> str:
    return "n/a" if milliseconds is None else f"{milliseconds / 1000:.1f} s"


def format_outcome(
    decision: Decision | None, refund: Decimal | None, charge: Decimal | None
) -> str:
    if decision is None:
        return "error"
    if refund is None or charge is None:
        return decision.value
    return f"{decision.value}, refund {refund:.2f}, charge {charge:.2f}"


def manual_count(rows: Sequence[Row]) -> str:
    reviewed = [row for row in rows if row.manual_correct is not None]
    if not reviewed:
        return "pending"
    correct = sum(row.manual_correct == "yes" for row in reviewed)
    pending = len(rows) - len(reviewed)
    return f"{correct}/{len(reviewed)}" + (f" ({pending} pending)" if pending else "")


def summary_row(variant: Variant, rows: Sequence[Row]) -> str:
    costs = [row.cost_usd for row in rows if row.cost_usd is not None]
    latencies = [row.latency_ms for row in rows if row.latency_ms is not None]
    calls = [row.model_calls for row in rows if row.model_calls is not None]
    unknown = len(rows) - len(costs)
    total = format_cost(sum(costs, Decimal(0))) + (f" ({unknown} unknown)" if unknown else "")
    failures = sum(row.failure is not None or row.error is not None for row in rows)
    return (
        f"| {variant.value} "
        f"| {sum(row.decision_matches for row in rows)}/{len(rows)} "
        f"| {manual_count(rows)} "
        f"| {total} "
        f"| {format_cost(sum(costs, Decimal(0)) / len(costs) if costs else None)} "
        f"| {format_seconds(statistics.median(latencies) if latencies else None)} "
        f"| {format_seconds(max(latencies, default=None))} "
        f"| {sum(calls)} "
        f"| {failures} |"
    )


def message_row(row: Row) -> str:
    expected = format_outcome(row.expected_decision, row.expected_refund, row.expected_charge)
    outcome = format_outcome(row.decision, row.refund_amount, row.change_fee)
    if row.failure is not None:
        outcome += f" (fallback: {row.failure.value})"
    calls = "n/a" if row.model_calls is None else str(row.model_calls)
    return (
        f"| {row.message_id} | {row.variant.value} "
        f"| {row.expected_type} / {row.triage_type} {'✓' if row.type_matches else '✗'} "
        f"| {expected} ({row.expected_rules}) "
        f"| {outcome} {'✓' if row.decision_matches else '✗'} "
        f"| {row.manual_correct or 'pending'} "
        f"| {format_cost(row.cost_usd)} | {format_seconds(row.latency_ms)} | {calls} |"
    )


def detail_lines(title: str, items: Sequence[str]) -> list[str]:
    return [f"## {title}", "", *(f"- {item}" for item in items), ""] if items else []


def render_markdown(
    rows: Sequence[Row], reasons: Mapping[str, str], model: str, effort: str
) -> str:
    """The report, built only from the CSV rows and the set file."""
    message_ids = list(dict.fromkeys(row.message_id for row in rows))
    lines = [
        "# H3 eval: fixed workflow vs agent",
        "",
        f"{len(message_ids)} messages, one run each; model {model}, effort {effort}.",
        "",
        "| Variant | Correct (automatic) | Correct (manual) | Total cost | Cost/message "
        "| p50 latency | Max latency | Model calls | Failures |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        *(summary_row(v, [row for row in rows if row.variant == v]) for v in Variant),
        "",
        "Notes:",
        "",
        "- Correct (automatic): the decision and both amounts equal the ones worked out from "
        "docs/domain.md. Correct (manual): the verdict of a person, from manual_correct in "
        f"{CSV_FILENAME}.",
        "- Both variants get the same triage. Its request is not included in cost, latency or "
        "model calls.",
        "- Both variants use calculate_penalty, so a correct amount of a change or refund says "
        "that it was called with the right input and copied, not that the model worked it out.",
        "- Messages of type other are not in the set: the pipeline escalates them before either "
        "variant runs.",
        "- With this few messages and one run each, a difference of one message is not evidence "
        "that one variant decides better.",
        "",
        "## Per message",
        "",
        "| Message | Variant | Type (expected / triage) | Expected | Proposed | Manual | Cost "
        "| Latency | Model calls |",
        "|---|---|---|---|---|---|---:|---:|---:|",
        *(message_row(row) for row in rows),
        "",
        *detail_lines("Why these messages", [f"{i}: {reasons.get(i, 'n/a')}" for i in message_ids]),
        *detail_lines(
            "Manual review notes",
            [
                f"{r.message_id} ({r.variant.value}): {r.manual_notes}"
                for r in rows
                if r.manual_notes
            ],
        ),
        *detail_lines(
            "Errors", [f"{r.message_id} ({r.variant.value}): {r.error}" for r in rows if r.error]
        ),
    ]
    return "\n".join(lines).rstrip("\n") + "\n"


def write_report(markdown: str, results_dir: Path = RESULTS_DIR) -> Path:
    results_dir.mkdir(parents=True, exist_ok=True)
    path = results_dir / REPORT_FILENAME
    path.write_text(markdown, encoding="utf-8")
    return path
