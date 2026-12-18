import asyncio
import csv
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import anthropic
import httpx2
import pytest
from anthropic.types import Usage

from faredesk.llm import Effort
from faredesk.triage.classify import PromptVersion
from faredesk.triage.messages import CustomerMessage
from faredesk.triage.models import RequestType, TicketTriage
from triage_eval import (
    PREDICTIONS_FILENAME,
    REPORT_FILENAME,
    Combination,
    EvalCase,
    EvalSetError,
    Prediction,
    build_combinations,
    load_eval_set,
    pair_cases,
    percentile,
    render_markdown,
    run_eval,
    summarize,
    summarize_all,
    write_results,
)

COMBO = Combination(model="claude-haiku-5-5", effort=Effort.LOW, prompt_version=PromptVersion.V1)
USAGE = Usage(input_tokens=1_000, output_tokens=200)


def message(message_id: str, text: str) -> CustomerMessage:
    return CustomerMessage(
        id=message_id,
        pnr="ABC234",
        channel="email",
        language="en",
        text=text,
        expected_type="change",
    )


def triage(request_type: RequestType, needs_human: bool = False) -> TicketTriage:
    return TicketTriage(
        reasoning="Test.",
        pnr=None,
        passenger_name=None,
        origin=None,
        destination=None,
        current_flight_date=None,
        requested_date=None,
        request_type=request_type,
        secondary_type=None,
        at_airport=False,
        summary="Test.",
        needs_human=needs_human,
        escalation_category="medical" if needs_human else None,
        needs_human_reason="Medical." if needs_human else None,
        suspicious_instructions=False,
    )


def prediction(
    expected: RequestType,
    predicted: RequestType | None,
    cost: str | None = "0.001",
    latency_ms: int | None = 100,
    needs_human: bool | None = False,
) -> Prediction:
    return Prediction(
        message_id="msg-001",
        combination=COMBO,
        expected=expected,
        predicted=predicted,
        needs_human=needs_human,
        cost_usd=Decimal(cost) if cost else None,
        latency_ms=latency_ms,
        failure=None if predicted else "parse_error",
    )


class FakeAsyncMessages:
    """Stands in for AsyncAnthropic.messages: answers from the text and tracks concurrency."""

    def __init__(self, answers: dict[str, Any]) -> None:
        # Message text -> TicketTriage to return, or an exception to raise.
        self.answers = answers
        self.in_flight = 0
        self.max_in_flight = 0
        self.calls = 0

    async def parse(self, **kwargs: Any) -> Any:  # noqa: ANN401
        self.calls += 1
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(0.01)
            content = kwargs["messages"][0]["content"]
            answer = next(value for text, value in self.answers.items() if text in content)
            if isinstance(answer, Exception):
                raise answer
            return SimpleNamespace(stop_reason="end_turn", parsed_output=answer, usage=USAGE)
        finally:
            self.in_flight -= 1


def fake_client(messages: FakeAsyncMessages) -> anthropic.AsyncAnthropic:
    return cast(anthropic.AsyncAnthropic, SimpleNamespace(messages=messages))


def test_load_eval_set(tmp_path: Path) -> None:
    path = tmp_path / "set.jsonl"
    path.write_text(
        '{"id": "msg-001", "expected_type": "change"}\n\n'
        '{"id": "msg-002", "expected_type": "other"}\n',
        encoding="utf-8",
    )

    assert load_eval_set(path) == [
        EvalCase(id="msg-001", expected_type="change"),
        EvalCase(id="msg-002", expected_type="other"),
    ]


def test_repository_eval_set_is_valid() -> None:
    assert len(load_eval_set()) > 0


def test_pair_cases_rejects_unknown_id() -> None:
    cases = [EvalCase(id="msg-999", expected_type="change")]

    with pytest.raises(EvalSetError, match="msg-999"):
        pair_cases(cases, {"msg-001": message("msg-001", "Hi")})


def test_build_combinations_covers_every_option() -> None:
    combinations = build_combinations()

    assert len(combinations) == 8
    assert len(set(combinations)) == 8
    assert combinations[0] == COMBO


@pytest.mark.parametrize(
    ("values", "pct", "expected"),
    [
        ([], 50, None),
        ([7], 95, 7),
        ([1, 2, 3, 4], 50, 2),
        ([5, 1, 4, 2, 3], 50, 3),
        (list(range(1, 21)), 95, 19),
        (list(range(1, 11)), 95, 10),
    ],
)
def test_percentile(values: list[int], pct: float, expected: int | None) -> None:
    assert percentile(values, pct) == expected


def test_percentile_rejects_out_of_range() -> None:
    with pytest.raises(ValueError):
        percentile([1], 0)


def test_failed_prediction_is_not_correct() -> None:
    assert prediction("other", None).correct is False
    assert prediction("other", "other").correct is True


def test_summarize() -> None:
    predictions = [
        prediction("change", "change", cost="0.002", latency_ms=100, needs_human=True),
        prediction("refund", "other", cost="0.004", latency_ms=300),
        prediction("other", None, cost=None, latency_ms=200, needs_human=True),
    ]

    summary = summarize(COMBO, predictions)

    assert summary.messages == 3
    assert summary.correct == 1
    assert summary.accuracy == pytest.approx(1 / 3)
    assert summary.needs_human == 2
    assert summary.failures == 1
    assert summary.total_cost_usd == Decimal("0.006")
    assert summary.cost_per_message_usd == Decimal("0.003")
    assert summary.latency_p50_ms == 200
    assert summary.latency_p95_ms == 300


def test_summarize_without_costs() -> None:
    summary = summarize(COMBO, [prediction("other", None, cost=None, latency_ms=None)])

    assert summary.cost_per_message_usd is None
    assert summary.latency_p50_ms is None


def test_run_eval_limits_concurrency_and_keeps_order() -> None:
    pairs = [
        (EvalCase(id=f"msg-{i:03}", expected_type="change"), message(f"msg-{i:03}", f"text {i}"))
        for i in range(10)
    ]
    answers: dict[str, Any] = {f"text {i}": triage("change") for i in range(10)}
    fake = FakeAsyncMessages(answers)
    combinations = build_combinations()
    seen: list[Prediction] = []

    predictions = asyncio.run(
        run_eval(
            fake_client(fake), pairs, combinations, max_concurrency=5, on_prediction=seen.append
        )
    )

    assert fake.calls == 80
    assert fake.max_in_flight == 5
    assert len(seen) == 80
    assert [p.combination for p in predictions[:10]] == [combinations[0]] * 10
    assert [p.message_id for p in predictions[:10]] == [case.id for case, _ in pairs]
    assert all(p.correct for p in predictions)


def test_run_eval_records_api_errors_and_wrong_answers() -> None:
    request = httpx2.Request("POST", "https://example.com")
    pairs = [
        (EvalCase(id="msg-001", expected_type="refund"), message("msg-001", "wrong")),
        (EvalCase(id="msg-002", expected_type="refund"), message("msg-002", "broken")),
    ]
    fake = FakeAsyncMessages(
        {"wrong": triage("change"), "broken": anthropic.APIConnectionError(request=request)}
    )

    predictions = asyncio.run(run_eval(fake_client(fake), pairs, [COMBO]))

    assert predictions[0].predicted == "change"
    assert predictions[0].correct is False
    assert predictions[0].cost_usd is not None
    assert predictions[1].failure == "api_error"
    assert predictions[1].predicted is None
    assert predictions[1].latency_ms is None


def test_run_eval_rejects_zero_concurrency() -> None:
    with pytest.raises(ValueError):
        asyncio.run(run_eval(fake_client(FakeAsyncMessages({})), [], [COMBO], max_concurrency=0))


def test_render_markdown_has_one_row_per_combination() -> None:
    combinations = build_combinations()
    summaries = summarize_all(combinations, [prediction("change", "change")])

    report = render_markdown(summaries, eval_set_size=10)

    rows = [line for line in report.splitlines() if line.startswith("| claude-")]
    assert len(rows) == 8
    assert "| claude-haiku-5-5 | low | v1 | 100% | 1/1 |" in rows[0]
    assert "| n/a | n/a |" in rows[1]  # A combination without predictions has no latency.


def test_write_results(tmp_path: Path) -> None:
    predictions = [prediction("change", "change"), prediction("refund", None, cost=None)]
    summaries = summarize_all([COMBO], predictions)

    report_path, csv_path = write_results(summaries, predictions, 2, tmp_path / "results")

    assert report_path.name == REPORT_FILENAME
    assert csv_path.name == PREDICTIONS_FILENAME
    assert "# H1 triage eval" in report_path.read_text(encoding="utf-8")
    with csv_path.open(encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert rows[0]["expected"] == "change"
    assert rows[0]["predicted"] == "change"
    assert rows[0]["correct"] == "True"
    assert rows[1]["predicted"] == ""
    assert rows[1]["correct"] == "False"
    assert rows[1]["failure"] == "parse_error"
    assert rows[1]["cost_usd"] == ""
