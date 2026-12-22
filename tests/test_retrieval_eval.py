from pathlib import Path

import pytest
from pydantic import ValidationError

from faredesk.booking import FareFamily
from faredesk.rag.chunking import ChunkStrategy, parse_document
from faredesk.rag.search import RetrievedChunk
from retrieval_eval import (
    REPORT_FILENAME,
    CaseResult,
    RelevantSection,
    RetrievalCase,
    Variant,
    best_summary,
    build_variants,
    evaluate_case,
    first_relevant_rank,
    format_chunk,
    load_eval_set,
    reciprocal_rank,
    render_markdown,
    run_eval,
    section_labels,
    summarize,
    summarize_all,
    write_report,
)

SECTION = Variant(strategy=ChunkStrategy.SECTION, family_filter=False)
FILTERED = Variant(strategy=ChunkStrategy.SECTION, family_filter=True)


def case(
    case_id: str = "ret-001",
    doc_id: str | None = "fare_basic",
    section: str | None = "3.1",
    family: FareFamily | None = FareFamily.BASIC,
    also: tuple[tuple[str, str], ...] = (),
) -> RetrievalCase:
    return RetrievalCase(
        id=case_id,
        lang="en",
        difficulty="easy",
        question=f"Question {case_id}?",
        fare_family=family,
        doc_id=doc_id,
        expected_section=section,
        also_relevant=[RelevantSection(doc_id=d, section=n) for d, n in also],
        note="",
    )


def chunk(doc_id: str, section: str, score: float = 0.5) -> RetrievedChunk:
    return RetrievedChunk(
        doc_id=doc_id,
        section_number=section,
        heading="h",
        content="Some | text",
        context_prefix=f"Title > {section} h",
        score=score,
    )


def result(
    c: RetrievalCase,
    rank: int | None,
    variant: Variant = SECTION,
    expected_rank: int | None = None,
) -> CaseResult:
    return CaseResult(
        case=c,
        variant=variant,
        chunks=[chunk("x", "1", 0.4)],
        rank=rank,
        expected_rank=rank if expected_rank is None else expected_rank,
    )


def test_load_eval_set_reads_the_repository_file() -> None:
    cases = load_eval_set(Path("evals/retrieval_set.jsonl"))

    assert len(cases) == 48
    assert cases[0].expected_key == ("fare_basic", "3.1")
    assert cases[-1].expected_key is None


def test_relevant_keys_join_expected_and_also_relevant() -> None:
    c = case(also=(("fare_basic", "8.2"),))

    assert c.relevant_keys == {("fare_basic", "3.1"), ("fare_basic", "8.2")}
    assert case(doc_id=None, section=None).relevant_keys == frozenset()


def test_case_rejects_doc_id_without_section() -> None:
    with pytest.raises(ValidationError, match="both be set or null"):
        case(section=None)


def test_build_variants_covers_both_strategies_with_and_without_filter() -> None:
    variants = build_variants()

    assert [(v.strategy.value, v.family_filter) for v in variants] == [
        ("section", False),
        ("section", True),
        ("fixed", False),
        ("fixed", True),
    ]
    assert variants[3].label == "fixed, family filter"


def test_first_relevant_rank_matches_doc_and_section() -> None:
    chunks = [chunk("fare_classic", "3.1"), chunk("fare_basic", "3.2"), chunk("fare_basic", "3.1")]

    assert first_relevant_rank({("fare_basic", "3.1")}, chunks) == 3
    assert first_relevant_rank({("fare_basic", "3.1"), ("fare_basic", "3.2")}, chunks) == 2
    assert first_relevant_rank({("fare_flex", "3.1")}, chunks) is None


def test_reciprocal_rank() -> None:
    assert reciprocal_rank(2) == 0.5
    assert reciprocal_rank(None) == 0.0


def test_evaluate_case_passes_family_only_with_the_filter() -> None:
    calls: list[tuple[str, str | None, int, str]] = []

    def search(query: str, family: str | None, k: int, strategy: str) -> list[RetrievedChunk]:
        calls.append((query, family, k, strategy))
        return [chunk("fare_basic", "3.1")]

    unfiltered = evaluate_case(case(), SECTION, search)
    filtered = evaluate_case(case(), FILTERED, search)

    assert [c[1] for c in calls] == [None, "Basic"]
    assert calls[0][2:] == (5, "section")
    assert unfiltered.rank == filtered.rank == 1


def test_evaluate_case_counts_also_relevant_only_in_rank() -> None:
    c = case(also=(("fare_basic", "8.2"),))
    chunks = [chunk("fare_basic", "8.2"), chunk("fare_basic", "3.1")]

    out = evaluate_case(c, SECTION, lambda *_: chunks)

    assert out.rank == 1
    assert out.expected_rank == 2


def test_evaluate_case_out_of_scope_has_no_rank() -> None:
    out = evaluate_case(case(doc_id=None, section=None), SECTION, lambda *_: [chunk("a", "1")])

    assert out.rank is None
    assert out.expected_rank is None


def test_run_eval_groups_results_by_variant() -> None:
    seen: list[str] = []
    results = run_eval(
        [case("a"), case("b")],
        [SECTION, FILTERED],
        lambda *_: [],
        on_result=lambda r: seen.append(r.case.id),
    )

    assert [(r.variant, r.case.id) for r in results] == [
        (SECTION, "a"),
        (SECTION, "b"),
        (FILTERED, "a"),
        (FILTERED, "b"),
    ]
    assert seen == ["a", "b", "a", "b"]


def test_summarize_computes_recall_and_mrr_without_out_of_scope() -> None:
    results = [
        result(case("a"), 1),
        result(case("b", section="2", also=(("fare_basic", "3.1"),)), 2, expected_rank=4),
        result(case("c"), None),
        result(case("d", doc_id=None, section=None, family=None), None),
    ]

    summary = summarize(SECTION, results, {("fare_basic", "3.1")})

    assert summary.questions == 3
    assert summary.any_relevant.recall_at_1 == pytest.approx(1 / 3)
    assert summary.any_relevant.recall_at_5 == pytest.approx(2 / 3)
    assert summary.any_relevant.mrr == pytest.approx((1 + 0.5) / 3)
    assert summary.expected_only.mrr == pytest.approx((1 + 0.25) / 3)
    # "b" counts: its also_relevant section is stored even though "2" is not.
    assert summary.reachable == 3


def test_best_summary_prefers_mrr_then_recall_at_1() -> None:
    labels = {ChunkStrategy.SECTION: set[tuple[str, str]]()}
    summaries = summarize_all(
        [SECTION, FILTERED],
        [result(case(), 2, SECTION), result(case(), 1, FILTERED)],
        labels,
    )

    assert best_summary(summaries).variant == FILTERED


def test_section_labels_reflect_where_fixed_windows_start() -> None:
    body = "## 1 Intro\n" + "a" * 50 + "\n## 2 Short\nb\n"
    doc = parse_document("fare_basic", "# Title\n" + body)

    labels = section_labels([doc])

    assert labels[ChunkStrategy.SECTION] == {("fare_basic", "1"), ("fare_basic", "2")}
    assert ("fare_basic", "2") not in labels[ChunkStrategy.FIXED]


def test_render_markdown_marks_best_and_lists_its_failures(tmp_path: Path) -> None:
    out_of_scope = case("ret-099", doc_id=None, section=None, family=None)
    results = [
        result(case("ret-001"), 1, SECTION),
        result(case("ret-002"), None, SECTION),
        result(out_of_scope, None, SECTION),
        result(case("ret-001"), None, FILTERED),
        result(case("ret-002"), None, FILTERED),
        result(out_of_scope, None, FILTERED),
    ]
    labels = {ChunkStrategy.SECTION: {("fare_basic", "3.1")}}
    summaries = summarize_all([SECTION, FILTERED], results, labels)

    markdown = render_markdown(summaries, results, 3)

    assert "| section, no filter **(best)** | 50% | 50% | 0.500 | 2/2 | 50% | 50% | 0.500 |" in (
        markdown
    )
    assert "## Failed questions: section, no filter" in markdown
    assert "### ret-002 (en, easy): not in the top 5" in markdown
    assert "### ret-001" not in markdown
    assert "1. `x §1` (0.400) Some \\| text" in markdown
    assert "also relevant: none; family: Basic." in markdown
    assert "| ret-099: Question ret-099? | 0.400 | 0.400 |" in markdown

    path = write_report(markdown, tmp_path / "results")
    assert path.name == REPORT_FILENAME
    assert path.read_text(encoding="utf-8") == markdown


def test_format_chunk_tags_relevant_sections() -> None:
    c = case(also=(("fare_basic", "8.2"),))

    assert "**[expected]**" in format_chunk(1, chunk("fare_basic", "3.1"), c)
    assert "**[also relevant]**" in format_chunk(1, chunk("fare_basic", "8.2"), c)
    assert "**[" not in format_chunk(1, chunk("fare_basic", "4.1"), c)
