"""Answer a question about the fare rules with the Claude API, grounded on retrieved chunks."""

import logging
import time
from collections.abc import Collection, Sequence
from decimal import Decimal
from enum import StrEnum
from html import escape
from pathlib import Path

import anthropic
import psycopg
from anthropic.types import MessageParam, ParsedMessage, TextBlockParam, Usage
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from faredesk.booking import FareFamily
from faredesk.llm import Effort, LLMError, get_client, to_llm_error
from faredesk.pricing import estimate_cost, get_price
from faredesk.rag.chunking import ChunkStrategy
from faredesk.rag.search import QueryEmbedder, RetrievedChunk, search_rules

logger = logging.getLogger(__name__)

# src/faredesk/rag/answer.py -> repository root is three levels above this package.
PROMPT_PATH = Path(__file__).resolve().parents[3] / "prompts" / "policy_answer.md"

DEFAULT_MODEL = "claude-sonnet-5-5"
# Winner of the H2 retrieval eval (evals/results/h2_retrieval.md): section chunks with the
# fare family filter, k=5.
RETRIEVAL_K = 5
RETRIEVAL_STRATEGY = ChunkStrategy.SECTION
# The answer is a few paragraphs; the rest is room for adaptive thinking.
MAX_TOKENS = 8_000


class CitedSection(BaseModel):
    """One section the answer relies on."""

    model_config = ConfigDict(frozen=True)

    doc_id: str = Field(description="doc_id of the <rule> tag, for example fare_classic.")
    section_number: str = Field(description="section of the <rule> tag, for example 4.2.")


class RuleAnswer(BaseModel):
    """Structured answer the model returns."""

    reasoning: str = Field(description="Which rules apply and why, worked out before answering.")
    answer: str = Field(description="Answer for the support agent, each statement cited.")
    cited_sections: list[CitedSection] = Field(description="Every section cited in answer.")
    found: bool = Field(description="False when the rules do not answer the question in full.")


class AnswerStatus(StrEnum):
    """Outcome of one question, set in code after the model answers."""

    ANSWERED = "answered"
    NOT_FOUND = "not_found"
    # A cited section is not among the retrieved chunks, or a found answer cites nothing.
    INVALID_CITATION = "invalid_citation"
    REFUSAL = "refusal"
    PARSE_ERROR = "parse_error"


class PolicyAnswer(BaseModel):
    """Answer to one policy question, the chunks it was built from and what it cost."""

    model_config = ConfigDict(frozen=True)

    question: str
    fare_family: FareFamily | None
    model: str
    effort: Effort
    status: AnswerStatus
    rule_answer: RuleAnswer
    invalid_citations: list[CitedSection]
    # Empty for a full-context answer, which sees every document instead of retrieved chunks.
    chunks: list[RetrievedChunk]
    # None when the answer could not be parsed: the SDK raises before returning the usage.
    # input_tokens is the uncached input only; cached tokens are counted apart.
    input_tokens: int | None
    output_tokens: int | None
    cache_creation_input_tokens: int | None = None
    cache_read_input_tokens: int | None = None
    cost_usd: Decimal | None
    retrieval_ms: int
    latency_ms: int  # model call only


class NoChunksError(ValueError):
    """Retrieval returned nothing, so there is nothing to ground an answer on."""


def load_system_prompt(path: Path = PROMPT_PATH) -> str:
    """Read the policy answer system prompt."""
    return path.read_text(encoding="utf-8")


def format_rule(chunk: RetrievedChunk) -> str:
    """One chunk as <rule doc_id="..." section="..." title="...">content</rule>."""
    attributes = (
        f'doc_id="{escape(chunk.doc_id)}" '
        f'section="{escape(chunk.section_number)}" '
        f'title="{escape(chunk.context_prefix)}"'
    )
    return f"<rule {attributes}>\n{chunk.content.strip()}\n</rule>"


def format_question(question: str, fare_family: FareFamily | None) -> str:
    """The question with the fare family, inside <question> tags."""
    family = fare_family.value if fare_family else "unknown"
    return f"<question>\nFare family: {family}\n{question.strip()}\n</question>"


def build_user_content(
    question: str, fare_family: FareFamily | None, chunks: Sequence[RetrievedChunk]
) -> str:
    """The retrieved rules, then the question with the fare family, each in its own tags."""
    rules = "\n".join(format_rule(chunk) for chunk in chunks)
    return f"<rules>\n{rules}\n</rules>\n\n{format_question(question, fare_family)}"


def normalize_section(number: str) -> str:
    """'§ 4.2.' -> '4.2', so a cosmetic difference is not taken for a wrong citation."""
    return number.strip().lstrip("§").strip().rstrip(".")


# (doc_id, normalized section number): how a citation is compared with a section.
SectionKey = tuple[str, str]


def citation_key(doc_id: str, section_number: str) -> SectionKey:
    return doc_id.strip(), normalize_section(section_number)


def invalid_citations_among(
    cited: Sequence[CitedSection], allowed: Collection[SectionKey]
) -> list[CitedSection]:
    """The citations whose key is not in allowed (keys built with citation_key)."""
    return [c for c in cited if citation_key(c.doc_id, c.section_number) not in allowed]


def chunk_keys(chunks: Sequence[RetrievedChunk]) -> set[SectionKey]:
    return {citation_key(chunk.doc_id, chunk.section_number) for chunk in chunks}


def find_invalid_citations(
    cited: Sequence[CitedSection], chunks: Sequence[RetrievedChunk]
) -> list[CitedSection]:
    """The citations that do not match any retrieved chunk."""
    return invalid_citations_among(cited, chunk_keys(chunks))


def decide_status(rule_answer: RuleAnswer, invalid: Sequence[CitedSection]) -> AnswerStatus:
    """invalid_citation wins over found: an answer built on unseen sections is not trusted."""
    if invalid:
        return AnswerStatus.INVALID_CITATION
    if not rule_answer.found:
        return AnswerStatus.NOT_FOUND
    if not rule_answer.cited_sections:
        return AnswerStatus.INVALID_CITATION
    return AnswerStatus.ANSWERED


def fallback_answer(reason: str) -> RuleAnswer:
    """Answer used when the model gives no usable answer."""
    return RuleAnswer(
        reasoning=f"Automatic answer failed: {reason}",
        answer="No answer could be produced; check the fare rules manually.",
        cited_sections=[],
        found=False,
    )


def elapsed_ms(start: float) -> int:
    """Milliseconds since a time.perf_counter() reading."""
    return round((time.perf_counter() - start) * 1000)


class PolicyCall(BaseModel):
    """Everything one answer request needs, and how to turn its response into a PolicyAnswer."""

    model_config = ConfigDict(frozen=True)

    question: str
    fare_family: FareFamily | None
    model: str
    effort: Effort
    chunks: list[RetrievedChunk]
    retrieval_ms: int

    def messages(self) -> list[MessageParam]:
        content = build_user_content(self.question, self.fare_family, self.chunks)
        return [{"role": "user", "content": content}]

    def allowed_keys(self) -> Collection[SectionKey]:
        """The sections a citation may point to: here, the retrieved chunks."""
        return chunk_keys(self.chunks)

    def describe_allowed(self) -> str:
        """What the model could cite, for the invalid citation warning."""
        return "retrieved " + ", ".join(f"{c.doc_id} §{c.section_number}" for c in self.chunks)

    def result(
        self,
        rule_answer: RuleAnswer,
        status: AnswerStatus,
        invalid: list[CitedSection],
        usage: Usage | None,
        latency_ms: int,
    ) -> PolicyAnswer:
        return PolicyAnswer(
            question=self.question,
            fare_family=self.fare_family,
            model=self.model,
            effort=self.effort,
            status=status,
            rule_answer=rule_answer,
            invalid_citations=invalid,
            chunks=self.chunks,
            input_tokens=usage.input_tokens if usage else None,
            output_tokens=usage.output_tokens if usage else None,
            cache_creation_input_tokens=usage.cache_creation_input_tokens if usage else None,
            cache_read_input_tokens=usage.cache_read_input_tokens if usage else None,
            cost_usd=estimate_cost(self.model, usage) if usage else None,
            retrieval_ms=self.retrieval_ms,
            latency_ms=latency_ms,
        )

    def from_parse_error(self, error: ValidationError, latency_ms: int) -> PolicyAnswer:
        reason = f"the answer did not match the schema ({error.error_count()} errors)."
        logger.warning("Policy answer parse error for %r: %s", self.question, reason)
        return self.result(fallback_answer(reason), AnswerStatus.PARSE_ERROR, [], None, latency_ms)

    def from_response(self, response: ParsedMessage[RuleAnswer], latency_ms: int) -> PolicyAnswer:
        usage = response.usage
        if response.stop_reason == "refusal":
            answer = fallback_answer("the model refused to answer.")
            return self.result(answer, AnswerStatus.REFUSAL, [], usage, latency_ms)
        if response.parsed_output is None:
            reason = f"no structured answer (stop reason: {response.stop_reason})."
            return self.result(
                fallback_answer(reason), AnswerStatus.PARSE_ERROR, [], usage, latency_ms
            )

        rule_answer = response.parsed_output
        invalid = invalid_citations_among(rule_answer.cited_sections, self.allowed_keys())
        status = decide_status(rule_answer, invalid)
        if status is AnswerStatus.INVALID_CITATION:
            cited = [f"{c.doc_id} §{c.section_number}" for c in invalid] or ["(no citations)"]
            logger.warning(
                "Invalid citation in policy answer for %r: cited %s; %s.",
                self.question,
                ", ".join(cited),
                self.describe_allowed(),
            )
        return self.result(rule_answer, status, invalid, usage, latency_ms)


def to_fare_family(value: FareFamily | str | None) -> FareFamily | None:
    """Accept 'Classic' or FareFamily.CLASSIC; raise ValueError for an unknown family."""
    if value is None or isinstance(value, FareFamily):
        return value
    try:
        return FareFamily(value)
    except ValueError as error:
        valid = ", ".join(f.value for f in FareFamily)
        raise ValueError(f"Unknown fare family '{value}'; expected one of: {valid}.") from error


def answer_from_chunks(
    question: str,
    fare_family: FareFamily | None,
    chunks: Sequence[RetrievedChunk],
    client: anthropic.Anthropic,
    model: str = DEFAULT_MODEL,
    effort: Effort = Effort.HIGH,
    retrieval_ms: int = 0,
    system: str | None = None,
) -> PolicyAnswer:
    """Ask the model to answer from the given chunks and validate its citations.

    A refusal or an unparseable answer returns a fallback with found=False instead of raising.
    Raises LLMError if the request itself fails.
    """
    call = PolicyCall(
        question=question,
        fare_family=fare_family,
        model=model,
        effort=effort,
        chunks=list(chunks),
        retrieval_ms=retrieval_ms,
    )
    return run_policy_call(call, client, system if system is not None else load_system_prompt())


def run_policy_call(
    call: PolicyCall, client: anthropic.Anthropic, system: str | Sequence[TextBlockParam]
) -> PolicyAnswer:
    """Send one answer request and turn the response into a PolicyAnswer.

    A refusal or an unparseable answer returns a fallback with found=False instead of raising.
    Raises LLMError if the request itself fails.
    """
    start = time.perf_counter()
    try:
        response = client.messages.parse(
            model=call.model,
            max_tokens=MAX_TOKENS,
            system=system,
            messages=call.messages(),
            output_format=RuleAnswer,
            output_config={"effort": call.effort.value},
        )
    except ValidationError as error:
        return call.from_parse_error(error, elapsed_ms(start))
    except anthropic.APIError as error:
        raise to_llm_error(error) from error
    return call.from_response(response, elapsed_ms(start))


def answer_policy_question(
    question: str,
    fare_family: FareFamily | str | None,
    *,
    model: str = DEFAULT_MODEL,
    effort: Effort = Effort.HIGH,
    client: anthropic.Anthropic | None = None,
    embedder: QueryEmbedder | None = None,
    connection: psycopg.Connection | None = None,
) -> PolicyAnswer:
    """Retrieve the RETRIEVAL_K closest fare rule chunks and answer the question from them.

    Raises ValueError for an empty question, an unknown fare family or a model without a
    price, NoChunksError when retrieval finds nothing, psycopg.Error for database failures and
    LLMError if the request fails.
    """
    family = to_fare_family(fare_family)
    get_price(model)  # Fail before paying for a request whose cost cannot be computed.

    start = time.perf_counter()
    chunks = search_rules(
        question,
        family.value if family else None,
        k=RETRIEVAL_K,
        strategy=RETRIEVAL_STRATEGY.value,
        embedder=embedder,
        connection=connection,
    )
    retrieval_ms = elapsed_ms(start)
    if not chunks:
        raise NoChunksError(
            f"No fare rule chunks found. Has 'faredesk ingest --strategy "
            f"{RETRIEVAL_STRATEGY.value}' run?"
        )

    try:
        client = client or get_client()
    except ValidationError as error:
        raise LLMError(f"Invalid settings: {error}") from error
    return answer_from_chunks(
        question, family, chunks, client, model=model, effort=effort, retrieval_ms=retrieval_ms
    )
