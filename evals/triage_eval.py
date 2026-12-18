"""Triage eval: request_type accuracy, escalations, cost and latency per configuration.

Runs classify for every combination of model, effort and prompt version over the messages
listed in evals/triage_set.jsonl, then writes a markdown summary and a CSV with every
prediction so the errors can be reviewed one by one.
"""

import asyncio
import csv
import itertools
import math
from collections.abc import Callable, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Literal

import anthropic
from pydantic import BaseModel, ConfigDict

from faredesk.llm import Effort, LLMError
from faredesk.triage.classify import PromptVersion, TriageResult, aclassify
from faredesk.triage.messages import CustomerMessage
from faredesk.triage.models import RequestType

EVAL_SET_PATH = Path("evals/triage_set.jsonl")
RESULTS_DIR = Path("evals/results")
REPORT_FILENAME = "h1_triage.md"
PREDICTIONS_FILENAME = "h1_triage_predictions.csv"

MODELS: tuple[str, ...] = ("claude-haiku-5-5", "claude-sonnet-5-5")
EFFORTS: tuple[Effort, ...] = (Effort.LOW, Effort.MEDIUM)
PROMPT_VERSIONS: tuple[PromptVersion, ...] = (PromptVersion.V1, PromptVersion.V2)
MAX_CONCURRENCY = 5

# refusal and parse_error come from classify; api_error is a request that failed after retries.
PredictionFailure = Literal["refusal", "parse_error", "api_error"]

CSV_COLUMNS = (
    "id",
    "model",
    "effort",
    "prompt_version",
    "expected",
    "predicted",
    "correct",
    "needs_human",
    "failure",
    "cost_usd",
    "latency_ms",
)


class EvalCase(BaseModel):
    """One line of the eval set: a message id and the request_type it should get."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    expected_type: RequestType


class Combination(BaseModel):
    """One configuration under test."""

    model_config = ConfigDict(frozen=True)

    model: str
    effort: Effort
    prompt_version: PromptVersion


class Prediction(BaseModel):
    """What one configuration answered for one message."""

    model_config = ConfigDict(frozen=True)

    message_id: str
    combination: Combination
    expected: RequestType
    # None when there is no model answer: a refusal, a parse error or a failed request.
    predicted: RequestType | None
    # None only for a failed request. A fallback triage counts as needs_human, as in production.
    needs_human: bool | None
    cost_usd: Decimal | None
    latency_ms: int | None
    failure: PredictionFailure | None

    @property
    def correct(self) -> bool:
        return self.predicted == self.expected


class CombinationSummary(BaseModel):
    """Aggregated metrics of one configuration."""

    model_config = ConfigDict(frozen=True)

    combination: Combination
    messages: int
    correct: int
    needs_human: int
    failures: int
    total_cost_usd: Decimal
    # Divided by the requests with a known cost: a parse error loses the usage.
    cost_per_message_usd: Decimal | None
    latency_p50_ms: int | None
    latency_p95_ms: int | None

    @property
    def accuracy(self) -> float:
        return self.correct / self.messages if self.messages else 0.0


class EvalSetError(ValueError):
    """The eval set refers to a message that does not exist."""


def load_eval_set(path: Path = EVAL_SET_PATH) -> list[EvalCase]:
    """Read the eval cases from a JSON Lines file. Raises ValidationError on a bad line."""
    with path.open(encoding="utf-8") as file:
        return [EvalCase.model_validate_json(line) for line in file if line.strip()]


def pair_cases(
    cases: Sequence[EvalCase], messages: dict[str, CustomerMessage]
) -> list[tuple[EvalCase, CustomerMessage]]:
    """Attach the message text to each case. Raises EvalSetError for an unknown id."""
    missing = [case.id for case in cases if case.id not in messages]
    if missing:
        raise EvalSetError(f"Messages not found: {', '.join(missing)}.")
    return [(case, messages[case.id]) for case in cases]


def build_combinations(
    models: Sequence[str] = MODELS,
    efforts: Sequence[Effort] = EFFORTS,
    prompt_versions: Sequence[PromptVersion] = PROMPT_VERSIONS,
) -> list[Combination]:
    """Every combination of model, effort and prompt version, in a stable order."""
    return [
        Combination(model=model, effort=effort, prompt_version=version)
        for model, effort, version in itertools.product(models, efforts, prompt_versions)
    ]


def percentile(values: Sequence[int], pct: float) -> int | None:
    """Nearest-rank percentile: the smallest value with at least pct% of values at or below it.

    Returns None for an empty sequence.
    """
    if not values:
        return None
    if not 0 < pct <= 100:
        raise ValueError("pct must be in (0, 100].")
    ordered = sorted(values)
    rank = math.ceil(pct / 100 * len(ordered))
    return ordered[rank - 1]


def prediction_from_result(
    case: EvalCase, combination: Combination, result: TriageResult
) -> Prediction:
    """Turn a classify result into a prediction. A fallback triage has no predicted type."""
    return Prediction(
        message_id=case.id,
        combination=combination,
        expected=case.expected_type,
        predicted=None if result.failure else result.triage.request_type,
        needs_human=result.triage.needs_human,
        cost_usd=result.cost_usd,
        latency_ms=result.latency_ms,
        failure=result.failure,
    )


def failed_prediction(case: EvalCase, combination: Combination) -> Prediction:
    """Prediction for a request that failed: no answer, no cost, no latency."""
    return Prediction(
        message_id=case.id,
        combination=combination,
        expected=case.expected_type,
        predicted=None,
        needs_human=None,
        cost_usd=None,
        latency_ms=None,
        failure="api_error",
    )


async def predict(
    client: anthropic.AsyncAnthropic,
    semaphore: asyncio.Semaphore,
    case: EvalCase,
    message: CustomerMessage,
    combination: Combination,
) -> Prediction:
    """Classify one message with one configuration, waiting for a free concurrency slot.

    A failed request becomes an api_error prediction so one error does not stop the run.
    """
    async with semaphore:
        try:
            result = await aclassify(
                message,
                model=combination.model,
                effort=combination.effort,
                client=client,
                prompt_version=combination.prompt_version,
            )
        except LLMError:
            return failed_prediction(case, combination)
    return prediction_from_result(case, combination, result)


async def run_eval(
    client: anthropic.AsyncAnthropic,
    pairs: Sequence[tuple[EvalCase, CustomerMessage]],
    combinations: Sequence[Combination],
    max_concurrency: int = MAX_CONCURRENCY,
    on_prediction: Callable[[Prediction], None] | None = None,
) -> list[Prediction]:
    """Run every combination over every case, with at most max_concurrency requests at once.

    Returns the predictions grouped by combination, in the order of combinations and pairs.
    """
    if max_concurrency < 1:
        raise ValueError("max_concurrency must be at least 1.")
    semaphore = asyncio.Semaphore(max_concurrency)

    async def run_one(case: EvalCase, message: CustomerMessage, combo: Combination) -> Prediction:
        prediction = await predict(client, semaphore, case, message, combo)
        if on_prediction is not None:
            on_prediction(prediction)
        return prediction

    # gather keeps the order of its arguments, whatever order the requests finish in.
    return await asyncio.gather(
        *(run_one(case, message, combo) for combo in combinations for case, message in pairs)
    )


def summarize(combination: Combination, predictions: Sequence[Prediction]) -> CombinationSummary:
    """Aggregate the predictions of one combination."""
    costs = [p.cost_usd for p in predictions if p.cost_usd is not None]
    latencies = [p.latency_ms for p in predictions if p.latency_ms is not None]
    total_cost = sum(costs, Decimal(0))
    return CombinationSummary(
        combination=combination,
        messages=len(predictions),
        correct=sum(p.correct for p in predictions),
        needs_human=sum(bool(p.needs_human) for p in predictions),
        failures=sum(p.failure is not None for p in predictions),
        total_cost_usd=total_cost,
        cost_per_message_usd=total_cost / len(costs) if costs else None,
        latency_p50_ms=percentile(latencies, 50),
        latency_p95_ms=percentile(latencies, 95),
    )


def summarize_all(
    combinations: Sequence[Combination], predictions: Sequence[Prediction]
) -> list[CombinationSummary]:
    """One summary per combination, in the order of combinations."""
    return [
        summarize(combo, [p for p in predictions if p.combination == combo])
        for combo in combinations
    ]


def format_usd(value: Decimal | None) -> str:
    return "n/a" if value is None else f"${value:.6f}"


def format_ms(value: int | None) -> str:
    return "n/a" if value is None else str(value)


def render_markdown(summaries: Sequence[CombinationSummary], eval_set_size: int) -> str:
    """Markdown report with one row per combination."""
    header = (
        "| Model | Effort | Prompt | Accuracy | Correct | needs_human | Failures "
        "| Total cost | Cost/message | p50 latency (ms) | p95 latency (ms) |"
    )
    separator = "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"
    rows = [
        f"| {s.combination.model} | {s.combination.effort.value} "
        f"| {s.combination.prompt_version.value} | {s.accuracy:.0%} "
        f"| {s.correct}/{s.messages} | {s.needs_human} | {s.failures} "
        f"| {format_usd(s.total_cost_usd)} | {format_usd(s.cost_per_message_usd)} "
        f"| {format_ms(s.latency_p50_ms)} | {format_ms(s.latency_p95_ms)} |"
        for s in summaries
    ]
    notes = [
        "",
        "Notes:",
        "",
        "- Accuracy compares request_type with expected_type. A refusal, parse error or failed "
        "request counts as wrong.",
        "- needs_human counts the messages a person would get, including fallback triages.",
        "- Cost uses input and output tokens only. Cost/message divides by the requests with a "
        "known cost: a parse error loses the usage.",
        "- Latency is the API call only, measured after waiting for a concurrency slot.",
        f"- Per-prediction details: {PREDICTIONS_FILENAME}.",
    ]
    title = [
        "# H1 triage eval",
        "",
        f"{eval_set_size} messages per combination.",
        "",
    ]
    return "\n".join([*title, header, separator, *rows, *notes]) + "\n"


def write_predictions_csv(predictions: Sequence[Prediction], path: Path) -> None:
    """One row per prediction, to review the errors."""
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(CSV_COLUMNS)
        for p in predictions:
            writer.writerow(
                (
                    p.message_id,
                    p.combination.model,
                    p.combination.effort.value,
                    p.combination.prompt_version.value,
                    p.expected,
                    p.predicted or "",
                    p.correct,
                    "" if p.needs_human is None else p.needs_human,
                    p.failure or "",
                    "" if p.cost_usd is None else f"{p.cost_usd:.6f}",
                    "" if p.latency_ms is None else p.latency_ms,
                )
            )


def write_results(
    summaries: Sequence[CombinationSummary],
    predictions: Sequence[Prediction],
    eval_set_size: int,
    results_dir: Path = RESULTS_DIR,
) -> tuple[Path, Path]:
    """Write the markdown report and the predictions CSV. Returns both paths."""
    results_dir.mkdir(parents=True, exist_ok=True)
    report_path = results_dir / REPORT_FILENAME
    predictions_path = results_dir / PREDICTIONS_FILENAME
    report_path.write_text(render_markdown(summaries, eval_set_size), encoding="utf-8")
    write_predictions_csv(predictions, predictions_path)
    return report_path, predictions_path
