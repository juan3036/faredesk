"""H2 answer eval: RAG (answer_policy_question) against full context (answer_full_context).

Runs a fixed subset of evals/retrieval_set.jsonl, listed by id in evals/rag_vs_full_set.jsonl,
through both variants and writes a markdown report with, per variant: the share of answers that
cite the expected section, the share of invalid citations, the average input and cache read
tokens, the total cost and the p50 latency. The subset keeps the cost of a run small and makes
every run cover the same 20 questions.

Questions are run one by one, RAG then full context for each, so the full-context cache entry
(5-minute TTL) stays warm between its requests. Every answer, with its stop reason and the raw
text of a failed one, is also saved as JSON Lines next to the report.
"""

import statistics
from collections.abc import Callable, Sequence
from decimal import Decimal
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from faredesk.llm import LLMError
from faredesk.rag.answer import (
    AnswerStatus,
    NoChunksError,
    PolicyAnswer,
    SectionKey,
    citation_key,
)
from retrieval_eval import RetrievalCase

SUBSET_PATH = Path("evals/rag_vs_full_set.jsonl")
RESULTS_DIR = Path("evals/results")
REPORT_STEM = "h2_rag_vs_full"


class Variant(StrEnum):
    """How the answer is grounded."""

    RAG = "rag"
    FULL_CONTEXT = "full_context"


# Answers one case with one variant; raises LLMError or NoChunksError when it cannot.
AnswerFn = Callable[[RetrievalCase], PolicyAnswer]


class SubsetEntry(BaseModel):
    """One line of the subset file: a case id and why it was chosen."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    tags: list[str]
    reason: str


class Outcome(BaseModel):
    """One case answered by one variant, or the error that stopped it."""

    model_config = ConfigDict(frozen=True)

    case: RetrievalCase
    variant: Variant
    answer: PolicyAnswer | None
    error: str | None = None

    @property
    def cited_keys(self) -> set[SectionKey]:
        if self.answer is None:
            return set()
        cited = self.answer.rule_answer.cited_sections
        return {citation_key(c.doc_id, c.section_number) for c in cited}

    @property
    def cites_expected(self) -> bool:
        expected = self.case.expected_key
        return expected is not None and citation_key(*expected) in self.cited_keys

    @property
    def answered_cites_expected(self) -> bool:
        """Answered with found=true and cites the expected section: stricter than cites_expected,
        which also counts a not_found answer that cites it."""
        answered = self.answer is not None and self.answer.status is AnswerStatus.ANSWERED
        return answered and self.cites_expected

    @property
    def cites_relevant(self) -> bool:
        relevant = {citation_key(*key) for key in self.case.relevant_keys}
        return bool(relevant & self.cited_keys)

    @property
    def found(self) -> bool | None:
        return None if self.answer is None else self.answer.rule_answer.found

    @property
    def citations(self) -> int:
        return 0 if self.answer is None else len(self.answer.rule_answer.cited_sections)

    @property
    def invalid_citations(self) -> int:
        return 0 if self.answer is None else len(self.answer.invalid_citations)

    @property
    def total_input_tokens(self) -> int | None:
        """Uncached input plus cache writes plus cache reads: everything the model read."""
        answer = self.answer
        if answer is None or answer.input_tokens is None:
            return None
        return (
            answer.input_tokens
            + (answer.cache_creation_input_tokens or 0)
            + (answer.cache_read_input_tokens or 0)
        )

    def has_status(self, status: AnswerStatus) -> bool:
        return self.answer is not None and self.answer.status is status

    @property
    def total_ms(self) -> int | None:
        """Retrieval plus the model call."""
        if self.answer is None:
            return None
        return self.answer.retrieval_ms + self.answer.latency_ms


class VariantSummary(BaseModel):
    """Metrics of one variant over the subset."""

    model_config = ConfigDict(frozen=True)

    variant: Variant
    cases: int
    errors: int
    in_scope: int
    cites_expected: int
    answered_cites_expected: int
    cites_relevant: int
    refusals: int
    parse_errors: int
    out_of_scope: int
    out_of_scope_not_found: int
    citations: int
    invalid_citations: int
    avg_input_tokens: float | None
    avg_uncached_input_tokens: float | None
    avg_cache_read_tokens: float | None
    avg_cache_write_tokens: float | None
    avg_output_tokens: float | None
    total_cost_usd: Decimal
    p50_total_ms: float | None
    p50_model_ms: float | None

    @property
    def cites_expected_rate(self) -> float:
        return self.cites_expected / self.in_scope if self.in_scope else 0.0

    @property
    def answered_cites_expected_rate(self) -> float:
        return self.answered_cites_expected / self.in_scope if self.in_scope else 0.0

    @property
    def cites_relevant_rate(self) -> float:
        return self.cites_relevant / self.in_scope if self.in_scope else 0.0

    @property
    def invalid_citation_rate(self) -> float:
        return self.invalid_citations / self.citations if self.citations else 0.0


def load_subset(path: Path = SUBSET_PATH) -> list[SubsetEntry]:
    """Read the subset file. Raises ValidationError on a bad line."""
    with path.open(encoding="utf-8") as file:
        return [SubsetEntry.model_validate_json(line) for line in file if line.strip()]


def select_cases(
    cases: Sequence[RetrievalCase], subset: Sequence[SubsetEntry]
) -> list[RetrievalCase]:
    """The cases named in the subset, in subset order. Raises ValueError for a repeated or
    unknown id, so a stale subset file fails before any request is paid for."""
    ids = [entry.id for entry in subset]
    repeated = sorted({i for i in ids if ids.count(i) > 1})
    if repeated:
        raise ValueError(f"Repeated ids in the subset: {', '.join(repeated)}.")
    by_id = {case.id: case for case in cases}
    unknown = [i for i in ids if i not in by_id]
    if unknown:
        raise ValueError(f"Subset ids not in the eval set: {', '.join(unknown)}.")
    return [by_id[i] for i in ids]


def run_case(case: RetrievalCase, variant: Variant, answer: AnswerFn) -> Outcome:
    """Answer one case; a failed request becomes an Outcome with the error, not an exception."""
    try:
        return Outcome(case=case, variant=variant, answer=answer(case))
    except (LLMError, NoChunksError) as error:
        return Outcome(case=case, variant=variant, answer=None, error=str(error))


def run_eval(
    cases: Sequence[RetrievalCase],
    answerers: dict[Variant, AnswerFn],
    on_outcome: Callable[[Outcome], None] | None = None,
) -> list[Outcome]:
    """Every case with every variant, interleaved: case 1 with each variant, then case 2..."""
    outcomes: list[Outcome] = []
    for case in cases:
        for variant, answer in answerers.items():
            outcome = run_case(case, variant, answer)
            if on_outcome is not None:
                on_outcome(outcome)
            outcomes.append(outcome)
    return outcomes


def mean(values: Sequence[int]) -> float | None:
    return statistics.fmean(values) if values else None


def median(values: Sequence[int]) -> float | None:
    return statistics.median(values) if values else None


def summarize(variant: Variant, outcomes: Sequence[Outcome]) -> VariantSummary:
    """Aggregate one variant. Token and latency averages cover the answers that report usage."""
    in_scope = [o for o in outcomes if o.case.expected_key is not None]
    out_of_scope = [o for o in outcomes if o.case.expected_key is None]
    answers = [o.answer for o in outcomes if o.answer is not None]
    with_usage = [a for a in answers if a.input_tokens is not None]
    totals = [t for o in outcomes if (t := o.total_input_tokens) is not None]
    total_ms = [t for o in outcomes if (t := o.total_ms) is not None]
    return VariantSummary(
        variant=variant,
        cases=len(outcomes),
        errors=sum(o.error is not None for o in outcomes),
        in_scope=len(in_scope),
        cites_expected=sum(o.cites_expected for o in in_scope),
        answered_cites_expected=sum(o.answered_cites_expected for o in in_scope),
        cites_relevant=sum(o.cites_relevant for o in in_scope),
        refusals=sum(o.has_status(AnswerStatus.REFUSAL) for o in outcomes),
        parse_errors=sum(o.has_status(AnswerStatus.PARSE_ERROR) for o in outcomes),
        out_of_scope=len(out_of_scope),
        out_of_scope_not_found=sum(o.found is False for o in out_of_scope),
        citations=sum(o.citations for o in outcomes),
        invalid_citations=sum(o.invalid_citations for o in outcomes),
        avg_input_tokens=mean(totals),
        avg_uncached_input_tokens=mean([a.input_tokens or 0 for a in with_usage]),
        avg_cache_read_tokens=mean([a.cache_read_input_tokens or 0 for a in with_usage]),
        avg_cache_write_tokens=mean([a.cache_creation_input_tokens or 0 for a in with_usage]),
        avg_output_tokens=mean([a.output_tokens or 0 for a in with_usage]),
        total_cost_usd=sum((a.cost_usd for a in answers if a.cost_usd is not None), Decimal(0)),
        p50_total_ms=median(total_ms),
        p50_model_ms=median([a.latency_ms for a in answers]),
    )


def summarize_all(variants: Sequence[Variant], outcomes: Sequence[Outcome]) -> list[VariantSummary]:
    return [summarize(v, [o for o in outcomes if o.variant == v]) for v in variants]


def format_number(value: float | None) -> str:
    return "n/a" if value is None else f"{value:,.0f}"


def format_ms(value: float | None) -> str:
    return "n/a" if value is None else f"{value / 1000:.1f} s"


def summary_row(s: VariantSummary) -> str:
    return (
        f"| {s.variant.value} "
        f"| {s.cites_expected_rate:.0%} ({s.cites_expected}/{s.in_scope}) "
        f"| {s.answered_cites_expected_rate:.0%} ({s.answered_cites_expected}/{s.in_scope}) "
        f"| {s.cites_relevant_rate:.0%} "
        f"| {s.invalid_citation_rate:.0%} ({s.invalid_citations}/{s.citations}) "
        f"| {s.out_of_scope_not_found}/{s.out_of_scope} "
        f"| {format_number(s.avg_input_tokens)} "
        f"| {format_number(s.avg_cache_read_tokens)} "
        f"| ${s.total_cost_usd:.4f} "
        f"| {format_ms(s.p50_total_ms)} "
        f"| {s.refusals} / {s.parse_errors} / {s.errors} |"
    )


def token_row(s: VariantSummary) -> str:
    return (
        f"| {s.variant.value} | {format_number(s.avg_uncached_input_tokens)} "
        f"| {format_number(s.avg_cache_write_tokens)} | {format_number(s.avg_cache_read_tokens)} "
        f"| {format_number(s.avg_output_tokens)} | {format_ms(s.p50_model_ms)} |"
    )


def outcome_cell(outcome: Outcome | None) -> str:
    """Status, then a check when the expected section (or found=false out of scope) is right."""
    if outcome is None:
        return "-"
    if outcome.answer is None:
        return "error"
    status = status_label(outcome.answer)
    if outcome.case.expected_key is None:
        return f"{status} {'✓' if outcome.found is False else '✗'}"
    mark = "✓" if outcome.cites_expected else ("~" if outcome.cites_relevant else "✗")
    return f"{status} {mark}"


def status_label(answer: PolicyAnswer) -> str:
    """The status, with the refusal category or the stop reason of a failed answer."""
    if answer.status is AnswerStatus.REFUSAL:
        return f"refusal ({answer.refusal_category or 'no category'})"
    if answer.status is AnswerStatus.PARSE_ERROR:
        return f"parse_error ({answer.stop_reason or 'no response'})"
    return answer.status.value


def render_cases(
    cases: Sequence[RetrievalCase],
    subset: Sequence[SubsetEntry],
    variants: Sequence[Variant],
    outcomes: Sequence[Outcome],
) -> list[str]:
    tags = {entry.id: ", ".join(entry.tags) for entry in subset}
    by_key = {(o.case.id, o.variant): o for o in outcomes}
    header = "| Case | Expected | Tags | " + " | ".join(v.value for v in variants) + " |"
    separator = "|---|---|---|" + "---|" * len(variants)
    rows = []
    for case in cases:
        expected = f"`{case.doc_id} §{case.expected_section}`" if case.expected_key else "none"
        cells = " | ".join(outcome_cell(by_key.get((case.id, v))) for v in variants)
        rows.append(f"| {case.id} | {expected} | {tags.get(case.id, '')} | {cells} |")
    return [header, separator, *rows]


def render_errors(outcomes: Sequence[Outcome]) -> list[str]:
    failed = [o for o in outcomes if o.error is not None]
    if not failed:
        return []
    return [
        "## Errors",
        "",
        *(f"- {o.case.id} ({o.variant.value}): {o.error}" for o in failed),
        "",
    ]


def render_markdown(
    summaries: Sequence[VariantSummary],
    cases: Sequence[RetrievalCase],
    subset: Sequence[SubsetEntry],
    outcomes: Sequence[Outcome],
    model: str,
    effort: str,
) -> str:
    variants = [s.variant for s in summaries]
    lines = [
        "# H2 answer eval: RAG vs full context",
        "",
        f"{len(cases)} questions from evals/rag_vs_full_set.jsonl; model {model}, effort {effort}.",
        "",
        "| Variant | Cites expected | Answered + cites expected | Cites any relevant "
        "| Invalid citations | Out of scope not found | Avg input tokens | Avg cache read tokens "
        "| Total cost | p50 latency | Refusals / parse errors / errors |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        *(summary_row(s) for s in summaries),
        "",
        "Input token breakdown (averages over the answers that report usage):",
        "",
        "| Variant | Uncached input | Cache write | Cache read | Output | p50 model latency |",
        "|---|---:|---:|---:|---:|---:|",
        *(token_row(s) for s in summaries),
        "",
        "Notes:",
        "",
        "- Cites expected: in-scope answers whose cited_sections include expected_section. "
        "Answered + cites expected also needs status answered (found=true). "
        "Cites any relevant also accepts an also_relevant section.",
        "- Invalid citations: cited sections that fail the citation check, over all cited "
        "sections. For RAG a valid citation is a retrieved chunk; for full context, any "
        "section of the documents.",
        "- Avg input tokens: uncached input plus cache writes plus cache reads, everything the "
        "model read per request.",
        "- Total cost includes cache writes (1.25x input) and cache reads, and the answers "
        "that were refused or did not parse.",
        "- Refusals show their stop_details category; parse errors show the stop reason.",
        "- p50 latency: retrieval plus the model call for RAG; the model call for full context.",
        "",
        "## Per question",
        "",
        "✓ cites the expected section (out of scope: found=false); ~ cites only an "
        "also_relevant section; ✗ neither.",
        "",
        *render_cases(cases, subset, variants, outcomes),
        "",
        *render_errors(outcomes),
    ]
    return "\n".join(lines).rstrip("\n") + "\n"


class AnswerRecord(BaseModel):
    """One line of the answers file: what one variant answered for one case."""

    model_config = ConfigDict(frozen=True)

    case_id: str
    variant: Variant
    expected: str | None
    error: str | None
    # The retrieved sections for RAG, as "doc_id §section"; empty for full context.
    retrieved: list[str]
    answer: PolicyAnswer | None


def to_record(outcome: Outcome) -> AnswerRecord:
    case = outcome.case
    answer = outcome.answer
    return AnswerRecord(
        case_id=case.id,
        variant=outcome.variant,
        expected=f"{case.doc_id} §{case.expected_section}" if case.expected_key else None,
        error=outcome.error,
        retrieved=[f"{c.doc_id} §{c.section_number}" for c in answer.chunks] if answer else [],
        # The chunks are summarized in retrieved; their full text would only bloat the file.
        answer=answer.model_copy(update={"chunks": []}) if answer else None,
    )


def output_stem(variants: Sequence[Variant]) -> str:
    """h2_rag_vs_full for every variant; a run of one variant gets its own files, so it does not
    overwrite the comparison."""
    if set(variants) == set(Variant):
        return REPORT_STEM
    return REPORT_STEM + "_" + "_".join(v.value for v in variants)


def write_report(markdown: str, stem: str = REPORT_STEM, results_dir: Path = RESULTS_DIR) -> Path:
    """Write the report and return its path."""
    results_dir.mkdir(parents=True, exist_ok=True)
    path = results_dir / f"{stem}.md"
    path.write_text(markdown, encoding="utf-8")
    return path


def write_answers(
    outcomes: Sequence[Outcome], stem: str = REPORT_STEM, results_dir: Path = RESULTS_DIR
) -> Path:
    """Write every answer as JSON Lines and return the path."""
    results_dir.mkdir(parents=True, exist_ok=True)
    path = results_dir / f"{stem}_answers.jsonl"
    lines = (to_record(outcome).model_dump_json() for outcome in outcomes)
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return path
