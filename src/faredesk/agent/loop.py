"""The agent loop: from a triaged customer message to a Proposal, with the Messages API only."""

import json
import time
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any

import anthropic
from anthropic.types import Message, MessageParam, ToolParam, ToolResultBlockParam, Usage
from pydantic import BaseModel, ConfigDict, ValidationError

from faredesk.agent.tools import (
    Confidence,
    Proposal,
    ToolName,
    ToolRegistry,
    database_dependencies,
)
from faredesk.db import get_connection
from faredesk.llm import Effort, LLMError, get_client, to_llm_error
from faredesk.policy.penalty import Decision
from faredesk.pricing import estimate_cost
from faredesk.triage.classify import (
    PROMPTS_DIR,
    REFERENCE_DATE,
    build_user_content,
    elapsed_ms,
    load_system_prompt,
)
from faredesk.triage.messages import CustomerMessage, Language
from faredesk.triage.models import TicketTriage

MODEL = "claude-sonnet-5-5"
EFFORT = Effort.HIGH
# Per response; includes the model's adaptive thinking.
MAX_TOKENS = 16_000
# One turn is one request to the model.
MAX_TURNS = 8

PROMPT_PATH = PROMPTS_DIR / "agent.md"
# src/faredesk/agent/loop.py -> repository root is three levels above this package.
RUNS_DIR = Path(__file__).resolve().parents[3] / "runs"

REMINDER = (
    "You ended your turn without submitting a proposal, so the case is still open. Call "
    "submit_proposal now. If you cannot settle the case, submit a proposal to escalate."
)

# Product text, not documentation: the customer reads it in their own language.
FALLBACK_REPLIES: dict[Language, str] = {
    "en": "Thank you for your message. A person on our team will review your case and reply.",
    "es": "Gracias por su mensaje. Una persona de nuestro equipo revisará su caso y le responderá.",
}


class AgentFailure(StrEnum):
    """Why a run ended without a proposal from the model."""

    TURN_LIMIT = "turn_limit"
    NO_PROPOSAL = "no_proposal"  # It ended its turn again after the reminder.
    STOPPED = "stopped"  # Refusal, token limit or any other stop; see stop_reason.
    # Fixed workflow only: parse() rejected the answer, and its usage and cost are lost.
    INVALID_OUTPUT = "invalid_output"


class TokenUsage(BaseModel):
    """Tokens and cost added up over every request. input_tokens excludes cached tokens."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    cost_usd: Decimal = Decimal(0)

    def add(self, usage: Usage) -> None:
        self.input_tokens += usage.input_tokens
        self.output_tokens += usage.output_tokens
        self.cache_creation_input_tokens += usage.cache_creation_input_tokens or 0
        self.cache_read_input_tokens += usage.cache_read_input_tokens or 0
        self.cost_usd += estimate_cost(MODEL, usage)


class AgentResult(BaseModel):
    """The proposal for one message plus what it took to get it."""

    model_config = ConfigDict(frozen=True)

    message_id: str
    proposal: Proposal
    turns: int
    # In call order, repeated calls included.
    tools_used: list[str]
    usage: TokenUsage
    latency_ms: int
    stop_reason: str | None
    # Set when proposal is a fallback built in code, not the model's answer.
    failure: AgentFailure | None
    transcript_path: Path


class Transcript:
    """A JSON Lines file with one event per line, written as they happen.

    If the run crashes, the file keeps everything up to that point and has no result event.
    """

    def __init__(self, runs_dir: Path, message_id: str) -> None:
        runs_dir.mkdir(parents=True, exist_ok=True)
        started_at = datetime.now().astimezone()
        self.path = runs_dir / f"{started_at:%Y-%m-%dT%H-%M-%S}_{message_id}.jsonl"
        self.path.touch(exist_ok=False)  # Never mix two runs in one file.

    def write(self, event: str, **data: Any) -> None:  # noqa: ANN401  # any JSON value
        entry = {"event": event, "at": datetime.now().astimezone().isoformat(), **data}
        with self.path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")


def build_first_message(message: CustomerMessage, triage: TicketTriage) -> str:
    """The triage as JSON, then the customer's text in its own tags."""
    return (
        f"<triage>\n{triage.model_dump_json(indent=2)}\n</triage>\n\n{build_user_content(message)}"
    )


def fallback_proposal(reason: str, language: Language) -> Proposal:
    """Escalation used when the model submits no valid proposal: a person must decide."""
    return Proposal(
        decision=Decision.ESCALATE,
        refund_amount=None,
        change_fee=None,
        currency="USD",
        rule_citations=[],
        customer_reply=FALLBACK_REPLIES[language],
        internal_notes=f"Automatic escalation: {reason} Review the original message.",
        confidence=Confidence.LOW,
    )


def request_message(
    client: anthropic.Anthropic, system: str, tools: list[ToolParam], messages: list[MessageParam]
) -> Message:
    """One request to the model with the whole conversation so far."""
    try:
        return client.messages.create(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            system=system,
            tools=tools,
            tool_choice={"type": "auto"},
            messages=messages,
            output_config={"effort": EFFORT.value},
            # Each turn resends the conversation; the part already sent is read from the cache.
            cache_control={"type": "ephemeral"},
        )
    except anthropic.APIError as error:
        raise to_llm_error(error) from error


def run_tool_calls(
    response: Message, registry: ToolRegistry, tools_used: list[str]
) -> tuple[list[ToolResultBlockParam], Proposal | None]:
    """Run every tool call of a response, in order.

    Returns one tool_result per call, and the proposal if submit_proposal accepted one.
    """
    results: list[ToolResultBlockParam] = []
    proposal: Proposal | None = None
    for block in response.content:
        if block.type != "tool_use":
            continue
        content, is_error = registry.execute(block.name, block.input)
        tools_used.append(block.name)
        results.append(
            {
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": content,
                "is_error": is_error,
            }
        )
        if block.name == ToolName.SUBMIT_PROPOSAL and not is_error:
            proposal = Proposal.model_validate(block.input)
    return results, proposal


def run_loop(
    message: CustomerMessage,
    triage: TicketTriage,
    client: anthropic.Anthropic,
    registry: ToolRegistry,
    system: str,
    transcript: Transcript,
) -> AgentResult:
    """Call the model and run its tools until it submits a proposal or the loop gives up."""
    start = time.perf_counter()
    tools = registry.definitions()
    messages: list[MessageParam] = []
    tools_used: list[str] = []
    usage = TokenUsage()
    turn = 0
    stop_reason: str | None = None
    reminded = False

    def add_user_message(content: str | list[ToolResultBlockParam]) -> None:
        messages.append({"role": "user", "content": content})
        transcript.write("user", turn=turn, content=content)

    def finish(proposal: Proposal, failure: AgentFailure | None = None) -> AgentResult:
        result = AgentResult(
            message_id=message.id,
            proposal=proposal,
            turns=turn,
            tools_used=tools_used,
            usage=usage,
            latency_ms=elapsed_ms(start),
            stop_reason=stop_reason,
            failure=failure,
            transcript_path=transcript.path,
        )
        transcript.write("result", result=result.model_dump(mode="json"))
        return result

    def give_up(failure: AgentFailure, reason: str) -> AgentResult:
        return finish(fallback_proposal(reason, message.language), failure)

    transcript.write("start", model=MODEL, effort=EFFORT.value, system=system, tools=tools)
    add_user_message(build_first_message(message, triage))

    for turn in range(1, MAX_TURNS + 1):
        response = request_message(client, system, tools, messages)
        stop_reason = response.stop_reason
        usage.add(response.usage)
        transcript.write("assistant", turn=turn, response=response.model_dump(mode="json"))
        # The API rejects an empty assistant message. Everything else goes back untouched,
        # thinking blocks included.
        if response.content:
            messages.append({"role": "assistant", "content": response.content})

        if stop_reason == "tool_use":
            results, proposal = run_tool_calls(response, registry, tools_used)
            add_user_message(results)
            if proposal is not None:
                return finish(proposal)
        elif stop_reason == "end_turn" and not reminded:
            reminded = True
            add_user_message(REMINDER)
        elif stop_reason == "end_turn":
            return give_up(
                AgentFailure.NO_PROPOSAL, "the agent submitted no proposal, even when reminded."
            )
        else:
            return give_up(
                AgentFailure.STOPPED, f"the model stopped early (stop reason: {stop_reason})."
            )

    return give_up(AgentFailure.TURN_LIMIT, f"the agent reached the limit of {MAX_TURNS} turns.")


def run_agent(
    message: CustomerMessage,
    triage: TicketTriage,
    *,
    client: anthropic.Anthropic | None = None,
    registry: ToolRegistry | None = None,
    runs_dir: Path = RUNS_DIR,
) -> AgentResult:
    """Propose a resolution for one triaged customer message.

    Without a registry, the tools use the database and the local embedding model. If the model
    submits no valid proposal, the result is an escalation with failure set. The conversation is
    saved to runs_dir. Raises LLMError if a request fails and lets database errors through.
    """
    try:
        client = client or get_client()
    except ValidationError as error:
        raise LLMError(f"Invalid settings: {error}") from error

    if registry is None:
        # Imported here: loading fastembed and onnxruntime is slow.
        from faredesk.rag.embeddings import Embedder

        # Autocommit: no transaction stays open while the model is thinking.
        with get_connection(autocommit=True) as connection:
            registry = ToolRegistry(database_dependencies(connection, Embedder()))
            return run_agent(message, triage, client=client, registry=registry, runs_dir=runs_dir)

    system = load_system_prompt(REFERENCE_DATE, PROMPT_PATH)
    transcript = Transcript(runs_dir, message.id)
    return run_loop(message, triage, client, registry, system, transcript)
