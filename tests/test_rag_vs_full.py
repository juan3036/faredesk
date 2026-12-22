from decimal import Decimal
from pathlib import Path

import pytest

import rag_vs_full as evaluation
from faredesk.llm import Effort, LLMError
from faredesk.rag.answer import AnswerStatus, CitedSection, PolicyAnswer, RuleAnswer
from rag_vs_full import Outcome, SubsetEntry, Variant
from retrieval_eval import RelevantSection, RetrievalCase, load_eval_set

REPO = Path(__file__).resolve().parents[1]


def case(
    case_id: str, doc_id: str | None = "fare_classic", section: str | None = "4.2"
) -> RetrievalCase:
    return RetrievalCase(
        id=case_id,
        lang="en",
        difficulty="easy",
        question=f"question {case_id}",
        fare_family=None,
        doc_id=doc_id,
        expected_section=section,
        also_relevant=[RelevantSection(doc_id="fare_classic", section="8.1")] if doc_id else [],
        note="",
    )


def answer(
    cited: list[tuple[str, str]],
    found: bool = True,
    invalid: int = 0,
    cache_read: int = 0,
    latency_ms: int = 1_000,
    retrieval_ms: int = 0,
) -> PolicyAnswer:
    sections = [CitedSection(doc_id=d, section_number=s) for d, s in cited]
    return PolicyAnswer(
        question="q",
        fare_family=None,
        model="claude-sonnet-5-5",
        effort=Effort.HIGH,
        status=AnswerStatus.ANSWERED if found else AnswerStatus.NOT_FOUND,
        rule_answer=RuleAnswer(reasoning="r", answer="a", cited_sections=sections, found=found),
        invalid_citations=sections[:invalid],
        chunks=[],
        input_tokens=100,
        output_tokens=50,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=cache_read,
        cost_usd=Decimal("0.01"),
        retrieval_ms=retrieval_ms,
        latency_ms=latency_ms,
    )


def test_subset_file_has_twenty_known_cases() -> None:
    subset = evaluation.load_subset(REPO / "evals" / "rag_vs_full_set.jsonl")
    cases = evaluation.select_cases(load_eval_set(REPO / "evals" / "retrieval_set.jsonl"), subset)

    assert len(cases) == 20
    assert [c.id for c in cases] == [e.id for e in subset]
    difficulties = {c.difficulty for c in cases}
    assert {"easy", "medium", "hard"} <= difficulties
    assert sum(c.expected_key is None for c in cases) == 2


def test_select_cases_rejects_unknown_and_repeated_ids() -> None:
    cases = [case("a")]
    with pytest.raises(ValueError, match="not in the eval set: b"):
        evaluation.select_cases(cases, [SubsetEntry(id="b", tags=[], reason="")])
    with pytest.raises(ValueError, match="Repeated ids"):
        evaluation.select_cases(cases, [SubsetEntry(id="a", tags=[], reason="")] * 2)


def test_outcome_citation_checks_normalize_sections() -> None:
    outcome = Outcome(
        case=case("a"), variant=Variant.RAG, answer=answer([("fare_classic", "§4.2.")])
    )
    only_relevant = Outcome(
        case=case("a"), variant=Variant.RAG, answer=answer([("fare_classic", "8.1")])
    )

    assert outcome.cites_expected and outcome.cites_relevant
    assert not only_relevant.cites_expected and only_relevant.cites_relevant


def test_run_eval_interleaves_variants_and_keeps_errors() -> None:
    def rag(c: RetrievalCase) -> PolicyAnswer:
        raise LLMError("boom")

    def full(c: RetrievalCase) -> PolicyAnswer:
        return answer([("fare_classic", "4.2")])

    outcomes = evaluation.run_eval(
        [case("a"), case("b")], {Variant.RAG: rag, Variant.FULL_CONTEXT: full}
    )

    assert [(o.case.id, o.variant) for o in outcomes] == [
        ("a", Variant.RAG),
        ("a", Variant.FULL_CONTEXT),
        ("b", Variant.RAG),
        ("b", Variant.FULL_CONTEXT),
    ]
    assert outcomes[0].error == "boom" and outcomes[0].answer is None


def test_summarize() -> None:
    in_scope = case("a")
    out_of_scope = case("z", None, None)
    outcomes = [
        Outcome(
            case=in_scope,
            variant=Variant.FULL_CONTEXT,
            answer=answer([("fare_classic", "4.2"), ("fare_x", "1")], invalid=1, cache_read=0),
        ),
        Outcome(
            case=case("b"),
            variant=Variant.FULL_CONTEXT,
            answer=answer([("fare_classic", "8.1")], cache_read=9_000, latency_ms=3_000),
        ),
        Outcome(
            case=out_of_scope,
            variant=Variant.FULL_CONTEXT,
            answer=answer([], found=False, cache_read=9_000, latency_ms=2_000),
        ),
        Outcome(case=case("c"), variant=Variant.FULL_CONTEXT, answer=None, error="boom"),
    ]

    s = evaluation.summarize(Variant.FULL_CONTEXT, outcomes)

    assert (s.in_scope, s.cites_expected, s.cites_relevant) == (3, 1, 2)
    assert (s.out_of_scope, s.out_of_scope_not_found) == (1, 1)
    assert (s.citations, s.invalid_citations) == (3, 1)
    assert s.errors == 1
    assert s.avg_cache_read_tokens == 6_000
    assert s.avg_input_tokens == 100 + 6_000
    assert s.total_cost_usd == Decimal("0.03")
    assert s.p50_total_ms == 2_000


def test_render_markdown_lists_every_case() -> None:
    cases = [case("a"), case("z", None, None)]
    subset = [
        SubsetEntry(id="a", tags=["easy"], reason=""),
        SubsetEntry(id="z", tags=[], reason=""),
    ]
    outcomes = [
        Outcome(case=cases[0], variant=v, answer=answer([("fare_classic", "4.2")])) for v in Variant
    ] + [Outcome(case=cases[1], variant=v, answer=answer([], found=False)) for v in Variant]
    summaries = evaluation.summarize_all(list(Variant), outcomes)

    text = evaluation.render_markdown(summaries, cases, subset, outcomes, "m", "high")

    assert "| rag | 100% (1/1)" in text
    assert "| a | `fare_classic §4.2` | easy | answered ✓ | answered ✓ |" in text
    assert "| z | none |  | not_found ✓ | not_found ✓ |" in text


def test_write_report(tmp_path: Path) -> None:
    path = evaluation.write_report("# report\n", tmp_path)

    assert path == tmp_path / "h2_rag_vs_full.md"
    assert path.read_text(encoding="utf-8") == "# report\n"
