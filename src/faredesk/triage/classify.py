"""Triage of one customer message with the Claude API."""

import time
from datetime import date
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Literal

import anthropic
from anthropic.types import MessageParam, OutputConfigParam, Usage
from pydantic import BaseModel, ConfigDict, ValidationError

from faredesk.llm import Effort, LLMError, get_client, to_llm_error
from faredesk.pricing import estimate_cost, get_price
from faredesk.reference import REFERENCE_NOW
from faredesk.triage.messages import CustomerMessage
from faredesk.triage.models import TicketTriage

# src/faredesk/triage/classify.py -> repository root is three levels above this package.
PROMPTS_DIR = Path(__file__).resolve().parents[3] / "prompts"
TODAY_PLACEHOLDER = "{today}"
# The "today" of the prompt: the date the bookings and scenarios were built from.
REFERENCE_DATE = REFERENCE_NOW.date()

# The triage JSON is short; the rest is room for adaptive thinking.
MAX_TOKENS = 4_096

TriageFailure = Literal["refusal", "parse_error"]


class PromptVersion(StrEnum):
    """Version of the triage system prompt, stored as prompts/triage_<version>.md."""

    V1 = "v1"  # Rules only.
    V2 = "v2"  # Rules plus few-shot examples.


def prompt_path(version: PromptVersion, prompts_dir: Path = PROMPTS_DIR) -> Path:
    """Path of the prompt file for a version."""
    return prompts_dir / f"triage_{version.value}.md"


class TriageResult(BaseModel):
    """Triage of one message plus what it cost to get it."""

    model_config = ConfigDict(frozen=True)

    message_id: str
    triage: TicketTriage
    model: str
    effort: Effort
    prompt_version: PromptVersion
    # None when the answer could not be parsed: the SDK raises before returning the usage.
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: Decimal | None
    latency_ms: int
    # Set when triage is a fallback built in code, not the model's answer.
    failure: TriageFailure | None = None


def load_system_prompt(today: date, path: Path) -> str:
    """Read the triage prompt and fill in today's date."""
    template = path.read_text(encoding="utf-8")
    if TODAY_PLACEHOLDER not in template:
        raise ValueError(f"{path} must contain {TODAY_PLACEHOLDER}.")
    return template.replace(TODAY_PLACEHOLDER, today.isoformat())


def build_user_content(message: CustomerMessage) -> str:
    """Wrap the customer text in tags so the model treats it as data, not instructions."""
    return f"<customer_message>\n{message.text}\n</customer_message>"


def fallback_triage(reason: str) -> TicketTriage:
    """Triage used when the model gives no usable answer: a person must read the message."""
    return TicketTriage(
        reasoning=f"Automatic triage failed: {reason}",
        pnr=None,
        passenger_name=None,
        origin=None,
        destination=None,
        current_flight_date=None,
        requested_date=None,
        request_type="other",
        secondary_type=None,
        at_airport=False,
        summary="Automatic triage failed; read the original message.",
        needs_human=True,
        # The schema has no category for a failed triage; not_covered is the closest one.
        escalation_category="not_covered",
        needs_human_reason=f"Automatic triage failed: {reason}",
        suspicious_instructions=False,
    )


def elapsed_ms(start: float) -> int:
    """Milliseconds since a time.perf_counter() reading."""
    return round((time.perf_counter() - start) * 1000)


def classify(
    message: CustomerMessage,
    model: str,
    effort: Effort,
    client: anthropic.Anthropic | None = None,
    today: date = REFERENCE_DATE,
    prompt_version: PromptVersion = PromptVersion.V1,
) -> TriageResult:
    """Triage one customer message.

    today defaults to the date of REFERENCE_NOW, the "now" the bookings and scenarios were
    built from, so relative dates in a message resolve the same way on any day.
    prompt_version picks the system prompt file, prompts/triage_<version>.md.
    A refusal or an answer that does not match TicketTriage returns a fallback triage with
    needs_human=True instead of raising. Raises ValueError for a model without a price and
    LLMError if the request itself fails.
    """
    get_price(model)  # Fail before paying for a request whose cost cannot be computed.
    system = load_system_prompt(today, prompt_path(prompt_version))
    messages: list[MessageParam] = [{"role": "user", "content": build_user_content(message)}]
    output_config: OutputConfigParam = {"effort": effort.value}

    try:
        client = client or get_client()
    except ValidationError as error:
        raise LLMError(f"Invalid settings: {error}") from error

    def result(
        triage: TicketTriage, usage: Usage | None, latency_ms: int, failure: TriageFailure | None
    ) -> TriageResult:
        return TriageResult(
            message_id=message.id,
            triage=triage,
            model=model,
            effort=effort,
            prompt_version=prompt_version,
            input_tokens=usage.input_tokens if usage else None,
            output_tokens=usage.output_tokens if usage else None,
            cost_usd=estimate_cost(model, usage) if usage else None,
            latency_ms=latency_ms,
            failure=failure,
        )

    start = time.perf_counter()
    try:
        response = client.messages.parse(
            model=model,
            max_tokens=MAX_TOKENS,
            system=system,
            messages=messages,
            output_format=TicketTriage,
            output_config=output_config,
        )
    except ValidationError as error:
        # parse() validates inside the call, so a bad answer (including a truncated one or an
        # empty refusal) arrives here and the response with its usage is lost.
        reason = f"the answer did not match the triage schema ({error.error_count()} errors)."
        return result(fallback_triage(reason), None, elapsed_ms(start), "parse_error")
    except anthropic.APIError as error:
        raise to_llm_error(error) from error
    latency_ms = elapsed_ms(start)

    if response.stop_reason == "refusal":
        return result(
            fallback_triage("the model refused to answer."), response.usage, latency_ms, "refusal"
        )
    if response.parsed_output is None:
        reason = f"no structured answer (stop reason: {response.stop_reason})."
        return result(fallback_triage(reason), response.usage, latency_ms, "parse_error")
    return result(response.parsed_output, response.usage, latency_ms, None)
