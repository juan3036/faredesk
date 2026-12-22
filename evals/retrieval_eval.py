"""Retrieval eval: recall@1, recall@5 and MRR of search_rules over evals/retrieval_set.jsonl.

Runs every question against four variants (section or fixed chunks, with or without the fare
family filter) and writes a markdown report with one row per variant and, below it, the
questions the best variant missed with the first results it did return.

A result is relevant when its doc_id and section_number equal the case's doc_id and
expected_section or one of its also_relevant sections. The same metrics are also computed
against expected_section alone ("strict"), to see how much also_relevant adds.
"""

from collections.abc import Callable, Collection, Sequence
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator

from faredesk.booking import FareFamily
from faredesk.rag.chunking import ChunkStrategy, FareRuleDocument
from faredesk.rag.ingest import build_chunks
from faredesk.rag.search import RetrievedChunk, preview

EVAL_SET_PATH = Path("evals/retrieval_set.jsonl")
RESULTS_DIR = Path("evals/results")
REPORT_FILENAME = "h2_retrieval.md"

SEARCH_K = 5
SHOWN_RESULTS = 3
PREVIEW_LENGTH = 80

# (doc_id, section_number): how a result is compared with the expected section.
SectionKey = tuple[str, str]

# Same signature as a call to search_rules: query, fare_family, k, strategy.
SearchFn = Callable[[str, str | None, int, str], list[RetrievedChunk]]


class RelevantSection(BaseModel):
    """A section that also answers the question; kept for reference, not scored."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    doc_id: str
    section: str


class RetrievalCase(BaseModel):
    """One line of the eval set. doc_id and expected_section are None for an out-of-scope
    question, which no document answers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    lang: str
    difficulty: str
    question: str
    fare_family: FareFamily | None
    doc_id: str | None
    expected_section: str | None
    also_relevant: list[RelevantSection]
    note: str

    @model_validator(mode="after")
    def _expected_is_complete(self) -> Self:
        if (self.doc_id is None) != (self.expected_section is None):
            raise ValueError(f"{self.id}: doc_id and expected_section must both be set or null.")
        return self

    @property
    def expected_key(self) -> SectionKey | None:
        if self.doc_id is None or self.expected_section is None:
            return None
        return (self.doc_id, self.expected_section)

    @property
    def relevant_keys(self) -> frozenset[SectionKey]:
        """expected_section plus also_relevant; empty for an out-of-scope question."""
        expected = self.expected_key
        if expected is None:
            return frozenset()
        return frozenset({expected, *((r.doc_id, r.section) for r in self.also_relevant)})


class Variant(BaseModel):
    """One retrieval configuration under test."""

    model_config = ConfigDict(frozen=True)

    strategy: ChunkStrategy
    family_filter: bool

    @property
    def label(self) -> str:
        return f"{self.strategy.value}, {'family filter' if self.family_filter else 'no filter'}"


class CaseResult(BaseModel):
    """What one variant returned for one question."""

    model_config = ConfigDict(frozen=True)

    case: RetrievalCase
    variant: Variant
    chunks: list[RetrievedChunk]
    # 1-based position of the first chunk from any relevant section (expected or
    # also_relevant); None when none of the k chunks is relevant.
    rank: int | None
    # Same, counting only the expected section.
    expected_rank: int | None


class Scores(BaseModel):
    """Recall@1, recall@5 and MRR over a list of ranks."""

    model_config = ConfigDict(frozen=True)

    questions: int
    hits_at_1: int
    hits_at_5: int
    reciprocal_rank_sum: float

    def _ratio(self, value: float) -> float:
        return value / self.questions if self.questions else 0.0

    @property
    def recall_at_1(self) -> float:
        return self._ratio(self.hits_at_1)

    @property
    def recall_at_5(self) -> float:
        return self._ratio(self.hits_at_5)

    @property
    def mrr(self) -> float:
        return self._ratio(self.reciprocal_rank_sum)


class VariantSummary(BaseModel):
    """Metrics of one variant over the in-scope questions."""

    model_config = ConfigDict(frozen=True)

    variant: Variant
    # Expected section or also_relevant counts as a hit: the main metrics.
    any_relevant: Scores
    # Only the expected section counts.
    expected_only: Scores
    # Questions with at least one relevant section that is the section_number of a stored chunk.
    reachable: int

    @property
    def questions(self) -> int:
        return self.any_relevant.questions


def load_eval_set(path: Path = EVAL_SET_PATH) -> list[RetrievalCase]:
    """Read the cases from a JSON Lines file. Raises ValidationError on a bad line."""
    with path.open(encoding="utf-8") as file:
        return [RetrievalCase.model_validate_json(line) for line in file if line.strip()]


def build_variants() -> list[Variant]:
    """section and fixed, each with and without the family filter, in a stable order."""
    return [
        Variant(strategy=strategy, family_filter=family_filter)
        for strategy in (ChunkStrategy.SECTION, ChunkStrategy.FIXED)
        for family_filter in (False, True)
    ]


def section_labels(
    documents: Sequence[FareRuleDocument],
) -> dict[ChunkStrategy, set[SectionKey]]:
    """The (doc_id, section_number) pairs each strategy stores, to know what can be found.

    A fixed chunk carries the section where its window starts, so a short section that never
    starts a window can never match by section_number.
    """
    return {
        strategy: {(c.doc_id, c.section_number) for c in build_chunks(documents, strategy)}
        for strategy in ChunkStrategy
    }


def first_relevant_rank(
    relevant: Collection[SectionKey], chunks: Sequence[RetrievedChunk]
) -> int | None:
    """1-based position of the first chunk from one of the relevant sections, or None."""
    for position, chunk in enumerate(chunks, start=1):
        if (chunk.doc_id, chunk.section_number) in relevant:
            return position
    return None


def reciprocal_rank(rank: int | None) -> float:
    return 0.0 if rank is None else 1.0 / rank


def evaluate_case(
    case: RetrievalCase, variant: Variant, search: SearchFn, k: int = SEARCH_K
) -> CaseResult:
    """Search one question with one variant and find where the relevant sections landed."""
    family = case.fare_family.value if variant.family_filter and case.fare_family else None
    chunks = search(case.question, family, k, variant.strategy.value)
    expected = case.expected_key
    return CaseResult(
        case=case,
        variant=variant,
        chunks=chunks,
        rank=first_relevant_rank(case.relevant_keys, chunks),
        expected_rank=None if expected is None else first_relevant_rank({expected}, chunks),
    )


def run_eval(
    cases: Sequence[RetrievalCase],
    variants: Sequence[Variant],
    search: SearchFn,
    on_result: Callable[[CaseResult], None] | None = None,
) -> list[CaseResult]:
    """Every variant over every case, grouped by variant in the order given."""
    results: list[CaseResult] = []
    for variant in variants:
        for case in cases:
            result = evaluate_case(case, variant, search)
            if on_result is not None:
                on_result(result)
            results.append(result)
    return results


def score_ranks(ranks: Sequence[int | None]) -> Scores:
    """Hits at 1 and at SEARCH_K and the sum of reciprocal ranks, one rank per question."""
    return Scores(
        questions=len(ranks),
        hits_at_1=sum(rank == 1 for rank in ranks),
        hits_at_5=sum(rank is not None and rank <= SEARCH_K for rank in ranks),
        reciprocal_rank_sum=sum(reciprocal_rank(rank) for rank in ranks),
    )


def summarize(
    variant: Variant, results: Sequence[CaseResult], labels: set[SectionKey]
) -> VariantSummary:
    """Aggregate one variant's results; out-of-scope questions are left out."""
    scored = [r for r in results if r.case.expected_key is not None]
    return VariantSummary(
        variant=variant,
        any_relevant=score_ranks([r.rank for r in scored]),
        expected_only=score_ranks([r.expected_rank for r in scored]),
        reachable=sum(bool(r.case.relevant_keys & labels) for r in scored),
    )


def summarize_all(
    variants: Sequence[Variant],
    results: Sequence[CaseResult],
    labels: dict[ChunkStrategy, set[SectionKey]],
) -> list[VariantSummary]:
    """One summary per variant, in the order of variants."""
    return [
        summarize(v, [r for r in results if r.variant == v], labels[v.strategy]) for v in variants
    ]


def best_summary(summaries: Sequence[VariantSummary]) -> VariantSummary:
    """Highest MRR; ties go to recall@1, then recall@5, then the earlier variant."""
    if not summaries:
        raise ValueError("No summaries to choose from.")
    return max(
        summaries,
        key=lambda s: (s.any_relevant.mrr, s.any_relevant.recall_at_1, s.any_relevant.recall_at_5),
    )


def format_section(key: SectionKey) -> str:
    return f"`{key[0]} §{key[1]}`"


def format_chunk(position: int, chunk: RetrievedChunk, case: RetrievalCase) -> str:
    """One result line, tagged when the chunk comes from a relevant section."""
    key = (chunk.doc_id, chunk.section_number)
    tag = ""
    if key == case.expected_key:
        tag = " **[expected]**"
    elif key in case.relevant_keys:
        tag = " **[also relevant]**"
    text = preview(chunk.content, PREVIEW_LENGTH).replace("|", "\\|")
    return f"{position}. {format_section(key)}{tag} ({chunk.score:.3f}) {text}"


def render_failures(results: Sequence[CaseResult]) -> list[str]:
    """One block per in-scope question with no relevant section ranked first."""
    failed = [r for r in results if r.case.expected_key is not None and r.rank != 1]
    if not failed:
        return ["No failed questions."]
    lines: list[str] = []
    for r in failed:
        found = "not in the top 5" if r.rank is None else f"found at rank {r.rank}"
        family = r.case.fare_family.value if r.case.fare_family else "none"
        also = ", ".join(format_section((a.doc_id, a.section)) for a in r.case.also_relevant)
        lines += [
            f"### {r.case.id} ({r.case.lang}, {r.case.difficulty}): {found}",
            "",
            f"> {r.case.question}",
            "",
            f"Expected `{r.case.doc_id} §{r.case.expected_section}`; "
            f"also relevant: {also or 'none'}; family: {family}.",
            "",
            *(format_chunk(i, c, r.case) for i, c in enumerate(r.chunks[:SHOWN_RESULTS], start=1)),
            "",
        ]
    return lines


def render_out_of_scope(variants: Sequence[Variant], results: Sequence[CaseResult]) -> list[str]:
    """Top-1 score of each out-of-scope question per variant, to choose a score threshold."""
    # Keyed by id: a case holds a list, so it cannot be hashed itself.
    cases = list({r.case.id: r.case for r in results if r.case.expected_key is None}.values())
    if not cases:
        return []
    top_score = {
        (r.case.id, r.variant): f"{r.chunks[0].score:.3f}" if r.chunks else "n/a" for r in results
    }
    header = "| Question | " + " | ".join(v.label for v in variants) + " |"
    separator = "|---|" + "---:|" * len(variants)
    rows = [
        f"| {c.id}: {c.question} | " + " | ".join(top_score[(c.id, v)] for v in variants) + " |"
        for c in cases
    ]
    return [
        "## Out-of-scope questions",
        "",
        "Top-1 score returned for questions no document answers; a score threshold should "
        "fall below in-scope answers and above these.",
        "",
        header,
        separator,
        *rows,
        "",
    ]


def render_markdown(
    summaries: Sequence[VariantSummary], results: Sequence[CaseResult], eval_set_size: int
) -> str:
    """The summary table, the failed questions of the best variant and the out-of-scope ones."""
    best = best_summary(summaries)
    questions = best.questions

    def metrics(scores: Scores) -> str:
        return f"{scores.recall_at_1:.0%} | {scores.recall_at_5:.0%} | {scores.mrr:.3f}"

    table = [
        "| Variant | Recall@1 | Recall@5 | MRR | Reachable "
        "| Strict recall@1 | Strict recall@5 | Strict MRR |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
        *(
            f"| {s.variant.label}{' **(best)**' if s is best else ''} "
            f"| {metrics(s.any_relevant)} | {s.reachable}/{s.questions} "
            f"| {metrics(s.expected_only)} |"
            for s in summaries
        ),
    ]
    notes = [
        "",
        "Notes:",
        "",
        "- A result is relevant when its doc_id and section_number match expected_section or "
        "one of the also_relevant sections, at any of the 5 positions. Recall@1 needs a relevant "
        "result first; MRR uses the position of the first relevant result.",
        "- Strict columns count only expected_section.",
        f"- {questions} in-scope questions of {eval_set_size}; out-of-scope ones are not scored.",
        "- The family filter only applies to questions with a fare_family; it keeps that "
        "family's chunks plus the special cases.",
        "- Reachable: questions with a relevant section that is the section_number of some "
        "stored chunk, the most recall@5 can reach. A fixed chunk takes the section where its "
        "window starts, so short sections are often unreachable.",
        "- Best variant: highest MRR, then recall@1, then recall@5 (non-strict).",
        "",
    ]
    best_results = [r for r in results if r.variant == best.variant]
    failures = [
        f"## Failed questions: {best.variant.label}",
        "",
        f"No relevant section ranked first; the first {SHOWN_RESULTS} results it returned.",
        "",
        *render_failures(best_results),
    ]
    title = ["# H2 retrieval eval", "", f"search_rules with k={SEARCH_K}.", ""]
    out_of_scope = render_out_of_scope([s.variant for s in summaries], results)
    lines = [*title, *table, *notes, *failures, *out_of_scope]
    return "\n".join(lines).rstrip("\n") + "\n"


def write_report(markdown: str, results_dir: Path = RESULTS_DIR) -> Path:
    """Write the report and return its path."""
    results_dir.mkdir(parents=True, exist_ok=True)
    path = results_dir / REPORT_FILENAME
    path.write_text(markdown, encoding="utf-8")
    return path
