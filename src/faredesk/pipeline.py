"""The full path of one customer message: triage first, then the agent if triage lets it through."""

from decimal import Decimal
from pathlib import Path

import anthropic
from pydantic import BaseModel, ConfigDict, computed_field

from faredesk.agent.loop import RUNS_DIR, AgentResult, fallback_proposal, run_agent
from faredesk.agent.tools import Proposal, ToolRegistry
from faredesk.llm import Effort
from faredesk.triage.classify import PromptVersion, TriageResult, classify
from faredesk.triage.messages import MESSAGES_PATH, load_message
from faredesk.triage.models import TicketTriage

# The triage settings chosen in docs/adr/0002-model-for-classification.md.
TRIAGE_MODEL = "claude-haiku-5-5"
TRIAGE_EFFORT = Effort.LOW
TRIAGE_PROMPT_VERSION = PromptVersion.V2


class PipelineResult(BaseModel):
    """The proposal for one message, with the result of each step and their totals."""

    model_config = ConfigDict(frozen=True)

    message_id: str
    proposal: Proposal
    triage: TriageResult
    # None when triage escalated the message and the agent never ran.
    agent: AgentResult | None

    @computed_field
    @property
    def cost_usd(self) -> Decimal | None:
        """Cost of both steps, or None if the cost of the triage is unknown."""
        if self.triage.cost_usd is None:
            return None
        return self.triage.cost_usd + (self.agent.usage.cost_usd if self.agent else Decimal(0))

    @computed_field
    @property
    def latency_ms(self) -> int:
        """Latency of both steps, which run one after the other."""
        return self.triage.latency_ms + (self.agent.latency_ms if self.agent else 0)

    @computed_field
    @property
    def turns(self) -> int:
        """Turns of the agent; the triage request is not one."""
        return self.agent.turns if self.agent else 0

    @computed_field
    @property
    def tools_used(self) -> list[str]:
        """Tools the agent called, in order and with repeated calls."""
        return self.agent.tools_used if self.agent else []


def escalation_reason(triage: TicketTriage) -> str | None:
    """Why the message goes straight to a person, or None if the agent can work on it."""
    if triage.needs_human:
        detail = (triage.needs_human_reason or "").strip().rstrip(".")
        return f"triage asked for a person: {detail}."
    if triage.request_type == "other":
        return "triage found no change, refund or baggage request."
    return None


def propose(
    message_id: str,
    *,
    path: Path = MESSAGES_PATH,
    client: anthropic.Anthropic | None = None,
    registry: ToolRegistry | None = None,
    runs_dir: Path = RUNS_DIR,
) -> PipelineResult:
    """Propose a resolution for the message with the given id.

    A message that triage marks as 'other' or needs_human is escalated without calling the
    agent. client, registry and runs_dir are passed on to the steps. Raises
    MessageNotFoundError for an unknown id, LLMError if a request fails, ToolServerError if the
    MCP server does, and lets database errors through.
    """
    message = load_message(message_id, path)
    triage = classify(
        message,
        model=TRIAGE_MODEL,
        effort=TRIAGE_EFFORT,
        client=client,
        prompt_version=TRIAGE_PROMPT_VERSION,
    )

    reason = escalation_reason(triage.triage)
    if reason is not None:
        proposal = fallback_proposal(reason, message.language)
        return PipelineResult(message_id=message.id, proposal=proposal, triage=triage, agent=None)

    agent = run_agent(message, triage.triage, client=client, registry=registry, runs_dir=runs_dir)
    return PipelineResult(
        message_id=message.id, proposal=agent.proposal, triage=triage, agent=agent
    )
