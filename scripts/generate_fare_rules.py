"""Generate the conditions-of-carriage documents in data/fare_rules/ from docs/domain.md.

There is one document per fare family and one per special case. Section 9 of domain.md
(internal handling policy) is removed before the text reaches the model, because customers
must not read it.
Run it with: uv run python scripts/generate_fare_rules.py
"""

import re
import sys
from decimal import Decimal
from pathlib import Path
from typing import Literal

import anthropic
from pydantic import BaseModel, ConfigDict

from faredesk.booking import FareFamily
from faredesk.llm import LLMError, get_client, stop_warning
from faredesk.pricing import estimate_cost

MODEL = "claude-opus-5-5"
MAX_TOKENS = 16_000

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
DOMAIN_PATH = REPOSITORY_ROOT / "docs" / "domain.md"
OUTPUT_DIR = REPOSITORY_ROOT / "data" / "fare_rules"

INTERNAL_SECTION_NUMBER = 9
SECTION_HEADING = re.compile(r"^## (\d+)\.", re.MULTILINE)

SYSTEM_PROMPT = """\
You write the conditions of carriage of Andes Air, a fictional airline, in the style of \
airline legal text: formal, precise and long, with numbered sections and sub-sections \
(for example "4.2 Refunds"). Write in English.

Rules you must follow:
- The business rules below are the only source of truth. Never invent amounts, deadlines, \
percentages, fees, exceptions or procedures that are not in them.
- Copy every amount, percentage and threshold exactly. You may restate a rule in legal \
language, add definitions and explain how the figures are calculated, but only from the rules.
- Do not mention internal rule identifiers (such as R01 or E03), the words "FareDesk", \
"escalate", "escalation" or database field names (such as ticket_price). Use plain terms \
such as "ticket price", "taxes and fees" and "base fare".
- When a request is not decided by the rules alone (a booking already cancelled by the \
passenger asking for a refund), say that it is reviewed individually by Andes Air and that \
no amount is promised.
- Do not write about topics that are absent from the rules (medical reasons, compensation, \
lost baggage, legal claims).
- Number the sections consecutively starting at 1. Sub-sections use "1.1", "1.2", and so on.
- The `number` field holds only the number ("4.2"), `heading` only the title and `body` the \
text of the section, without repeating the number or the title.
"""


class DocSection(BaseModel):
    """A numbered section of a document."""

    model_config = ConfigDict(frozen=True)

    number: str
    heading: str
    body: str


class FareRuleDoc(BaseModel):
    """One conditions-of-carriage document."""

    model_config = ConfigDict(frozen=True)

    doc_id: str
    fare_family: FareFamily | Literal["all"]
    title: str
    sections: list[DocSection]


class DocRequest(BaseModel):
    """What one document must cover."""

    model_config = ConfigDict(frozen=True)

    doc_id: str
    fare_family: FareFamily | Literal["all"]
    title: str
    scope: str


class GenerationResult(BaseModel):
    """A generated document and what it cost."""

    doc: FareRuleDoc
    cost_usd: Decimal


FARE_SCOPE = (
    "Cover: how the fare is defined (included bags, carry-on), voluntary changes, voluntary "
    "refunds by time to departure with the exact amount formulas, the 24-hour grace window "
    "as it applies to this fare, changes made by the airline, no-shows and the worked "
    "examples that apply to this fare. Do not describe the other fare families."
)

REQUESTS: list[DocRequest] = [
    *(
        DocRequest(
            doc_id=f"fare_{family.value.lower()}",
            fare_family=family,
            title=f"Conditions of Carriage: {family.value} Fare",
            scope=f"The {family.value} fare family. {FARE_SCOPE}",
        )
        for family in FareFamily
    ),
    DocRequest(
        doc_id="special_grace_window",
        fare_family="all",
        title="Conditions of Carriage: 24-Hour Grace Window",
        scope=(
            "The grace window of the first 24 hours after purchase, which applies to all "
            "fares: both conditions, the three examples, and the resulting refund and change "
            "treatment."
        ),
    ),
    DocRequest(
        doc_id="special_airline_changes",
        fare_family="all",
        title="Conditions of Carriage: Changes Made by the Airline",
        scope=(
            "Airline cancellations and significant schedule changes (the 3-hour and 6-hour "
            "thresholds), the passenger's choice between refund and change, and what happens "
            "when the schedule change is below the threshold. Applies to all fares."
        ),
    ),
    DocRequest(
        doc_id="special_baggage",
        fare_family="all",
        title="Conditions of Carriage: Checked Baggage",
        scope=(
            "Adding checked baggage: price by position of the bag counting those included in "
            "the fare, the worked example, overweight bags, bags over the maximum weight, and "
            "when baggage cannot be added. Applies to all fares."
        ),
    ),
    DocRequest(
        doc_id="special_after_departure",
        fare_family="all",
        title="Conditions of Carriage: Flown Flights, No-Shows and Cancelled Bookings",
        scope=(
            "Flights already flown, bookings cancelled by the passenger (changes and refunds) "
            "and no-shows, for each fare family. Applies to all fares."
        ),
    ),
]


def customer_rules(domain_text: str) -> str:
    """Return domain.md without the internal section 9, so customers never see it."""
    starts = [match.start() for match in SECTION_HEADING.finditer(domain_text)]
    numbers = [int(match.group(1)) for match in SECTION_HEADING.finditer(domain_text)]
    kept: list[str] = [domain_text[: starts[0]]]
    for index, number in enumerate(numbers):
        end = starts[index + 1] if index + 1 < len(starts) else len(domain_text)
        if number != INTERNAL_SECTION_NUMBER:
            kept.append(domain_text[starts[index] : end])
    return "".join(kept).rstrip() + "\n"


def build_prompt(request: DocRequest, rules: str) -> str:
    """Build the user message for one document."""
    return (
        f"Business rules:\n\n<rules>\n{rules}</rules>\n\n"
        f"Write the document with doc_id '{request.doc_id}', fare_family "
        f"'{request.fare_family}' and title '{request.title}'.\n"
        f"Scope: {request.scope}"
    )


def render_markdown(doc: FareRuleDoc) -> str:
    """Render a document as markdown."""
    lines = [f"# {doc.title}", ""]
    for section in doc.sections:
        lines += [f"## {section.number} {section.heading}", "", section.body.strip(), ""]
    return "\n".join(lines)


def generate_doc(client: anthropic.Anthropic, request: DocRequest, rules: str) -> GenerationResult:
    """Ask the model for one document. Raises LLMError if there is no usable answer."""
    try:
        message = client.messages.parse(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": build_prompt(request, rules)}],
            output_format=FareRuleDoc,
        )
    except anthropic.APIError as error:
        raise LLMError(f"{request.doc_id}: {error}") from error

    warning = stop_warning(message.stop_reason)
    if warning is not None or message.parsed_output is None:
        raise LLMError(f"{request.doc_id}: {warning or 'no structured answer'}")
    return GenerationResult(doc=message.parsed_output, cost_usd=estimate_cost(MODEL, message.usage))


def main() -> int:
    rules = customer_rules(DOMAIN_PATH.read_text(encoding="utf-8"))
    client = get_client()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    total = Decimal(0)
    for request in REQUESTS:
        try:
            result = generate_doc(client, request, rules)
        except LLMError as error:
            print(f"Failed: {error}", file=sys.stderr)
            print(f"Total cost so far: ${total:.4f}", file=sys.stderr)
            return 1
        path = OUTPUT_DIR / f"{request.doc_id}.md"
        path.write_text(render_markdown(result.doc), encoding="utf-8")
        total += result.cost_usd
        print(f"{path.relative_to(REPOSITORY_ROOT)}  ${result.cost_usd:.4f}")

    print(f"Total cost: ${total:.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
