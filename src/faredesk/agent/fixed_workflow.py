"""The fixed alternative to the agent loop: code runs the steps, the model only writes.

Every message goes through the same steps in the same order: get_booking, search_fare_rules,
calculate_penalty and one request to the model, which writes the Proposal from their results.
The steps run through the same ToolRegistry as the agent, and the result has the same type, so
both can be compared directly.
"""

import time
from pathlib import Path
from typing import Any

import anthropic
from pydantic import ValidationError

from faredesk.agent.loop import (
    EFFORT,
    MAX_TOKENS,
    MODEL,
    RUNS_DIR,
    AgentFailure,
    AgentResult,
    TokenUsage,
    Transcript,
    build_first_message,
    fallback_proposal,
)
from faredesk.agent.tools import Proposal, ToolName, ToolRegistry, database_dependencies
from faredesk.booking import Booking, FareFamily
from faredesk.db import get_connection
from faredesk.llm import LLMError, get_client, to_llm_error
from faredesk.policy.penalty import RequestType
from faredesk.triage.classify import (
    PROMPTS_DIR,
    REFERENCE_DATE,
    elapsed_ms,
    load_system_prompt,
)
from faredesk.triage.messages import CustomerMessage
from faredesk.triage.models import TicketTriage

PROMPT_PATH = PROMPTS_DIR / "fixed_workflow.md"


def penalty_input(triage: TicketTriage) -> dict[str, Any] | None:
    """The input of calculate_penalty for the main request, or None if it does not apply.

    The triage has no field for a claimed airline cancellation, schedule change or no-show, so
    those claims are not passed: only the model can notice that they contradict the booking.
    """
    if triage.request_type not in tuple(RequestType):
        return None
    is_change = triage.request_type == RequestType.CHANGE
    return {
        "pnr": triage.pnr,
        "request_type": triage.request_type,
        "requested_new_date": triage.requested_date if is_change else None,
        "medical_reason": triage.escalation_category == "medical",
    }


def format_part(tag: str, status: str, content: str) -> str:
    return f'<{tag} status="{status}">\n{content}\n</{tag}>'


def gather_facts(triage: TicketTriage, registry: ToolRegistry) -> tuple[str, list[str]]:
    """Run the three lookups in their fixed order.

    Returns their results as the text the model reads, and the names of the tools that ran. A
    lookup that fails or does not apply is reported in the text; the next ones still run.
    """
    parts: list[str] = []
    tools_used: list[str] = []

    def run(tag: str, name: ToolName, tool_input: dict[str, Any]) -> str | None:
        content, is_error = registry.execute(name.value, tool_input)
        tools_used.append(name.value)
        parts.append(format_part(tag, "error" if is_error else "ok", content))
        return None if is_error else content

    def skip(tag: str, reason: str) -> None:
        parts.append(format_part(tag, "skipped", reason))

    no_pnr = "The message has no PNR, so there is no booking to read."
    fare_family: FareFamily | None = None
    if triage.pnr is None:
        skip("booking", no_pnr)
    else:
        booking = run("booking", ToolName.GET_BOOKING, {"pnr": triage.pnr})
        if booking is not None:
            fare_family = Booking.model_validate_json(booking).fare_family

    run(
        "fare_rules",
        ToolName.SEARCH_FARE_RULES,
        {"question": triage.summary, "fare_family": fare_family},
    )

    request = penalty_input(triage)
    if request is None:
        skip("penalty", "The main request is not a change or a refund.")
    elif triage.pnr is None:
        skip("penalty", no_pnr)
    else:
        run("penalty", ToolName.CALCULATE_PENALTY, request)

    return "\n\n".join(parts), tools_used


def run_steps(
    message: CustomerMessage,
    triage: TicketTriage,
    client: anthropic.Anthropic,
    registry: ToolRegistry,
    system: str,
    transcript: Transcript,
) -> AgentResult:
    """Gather the facts, then ask the model once for the proposal."""
    start = time.perf_counter()
    usage = TokenUsage()
    stop_reason: str | None = None
    transcript.write("start", model=MODEL, effort=EFFORT.value, system=system)

    facts, tools_used = gather_facts(triage, registry)
    content = f"{facts}\n\n{build_first_message(message, triage)}"
    transcript.write("user", turn=1, content=content)

    def finish(proposal: Proposal, failure: AgentFailure | None = None) -> AgentResult:
        result = AgentResult(
            message_id=message.id,
            proposal=proposal,
            turns=1,
            tools_used=tools_used,
            usage=usage,
            latency_ms=elapsed_ms(start),
            stop_reason=stop_reason,
            failure=failure,
            transcript_path=transcript.path,
        )
        transcript.write("result", result=result.model_dump(mode="json"))
        return result

    try:
        response = client.messages.parse(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            system=system,
            messages=[{"role": "user", "content": content}],
            output_format=Proposal,
            output_config={"effort": EFFORT.value},
        )
    except ValidationError as error:
        # parse() validates inside the call, so the response and its usage are lost.
        reason = f"the model's proposal was not valid ({error.error_count()} errors)."
        return finish(fallback_proposal(reason, message.language), AgentFailure.INVALID_OUTPUT)
    except anthropic.APIError as error:
        raise to_llm_error(error) from error

    stop_reason = response.stop_reason
    usage.add(response.usage)
    transcript.write("assistant", turn=1, response=response.model_dump(mode="json"))
    if stop_reason != "end_turn" or response.parsed_output is None:
        reason = f"the model stopped early (stop reason: {stop_reason})."
        return finish(fallback_proposal(reason, message.language), AgentFailure.STOPPED)
    return finish(response.parsed_output)


def run_fixed(
    message: CustomerMessage,
    triage: TicketTriage,
    *,
    client: anthropic.Anthropic | None = None,
    registry: ToolRegistry | None = None,
    runs_dir: Path = RUNS_DIR,
) -> AgentResult:
    """Propose a resolution for one triaged customer message with a fixed sequence of steps.

    Takes the same arguments as run_agent, returns the same type and raises the same errors.
    turns is always 1. With failure INVALID_OUTPUT the usage is unknown and reads as zero.
    """
    try:
        client = client or get_client()
    except ValidationError as error:
        raise LLMError(f"Invalid settings: {error}") from error

    if registry is None:
        # Imported here: loading fastembed and onnxruntime is slow.
        from faredesk.rag.embeddings import Embedder

        # Autocommit: no transaction stays open while the model is writing.
        with get_connection(autocommit=True) as connection:
            registry = ToolRegistry(database_dependencies(connection, Embedder()))
            return run_fixed(message, triage, client=client, registry=registry, runs_dir=runs_dir)

    system = load_system_prompt(REFERENCE_DATE, PROMPT_PATH)
    transcript = Transcript(runs_dir, f"{message.id}_fixed")
    return run_steps(message, triage, client, registry, system, transcript)
