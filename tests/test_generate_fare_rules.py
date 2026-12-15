from pathlib import Path

from generate_fare_rules import (
    DOMAIN_PATH,
    REQUESTS,
    DocSection,
    FareRuleDoc,
    build_prompt,
    customer_rules,
    render_markdown,
)


def test_customer_rules_drop_the_internal_section() -> None:
    rules = customer_rules(Path(DOMAIN_PATH).read_text(encoding="utf-8"))
    assert "## 9." not in rules
    assert "Internal handling policy" not in rules
    assert "E03" not in rules
    assert "## 8. After departure" in rules
    assert "## 10. Calculation examples" in rules


def test_each_request_has_a_unique_doc_id() -> None:
    ids = [request.doc_id for request in REQUESTS]
    assert len(ids) == len(set(ids)) == 7


def test_prompt_contains_rules_and_scope() -> None:
    prompt = build_prompt(REQUESTS[0], "RULES")
    assert "RULES" in prompt
    assert REQUESTS[0].doc_id in prompt


def test_render_markdown_numbers_sections() -> None:
    doc = FareRuleDoc(
        doc_id="x",
        fare_family="all",
        title="Title",
        sections=[DocSection(number="4.2", heading="Refunds", body="Text.")],
    )
    assert render_markdown(doc) == "# Title\n\n## 4.2 Refunds\n\nText.\n"
