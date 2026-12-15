import random
from collections import Counter
from pathlib import Path

import pytest

from faredesk.llm import LLMError
from generate_messages import (
    BATCH_SIZE,
    BOOKINGS_PATH,
    CustomerMessage,
    MessageSpec,
    build_prompt,
    build_specs,
    check_batch,
    load_bookings,
    split_batches,
    write_messages,
)


def make_specs() -> list[MessageSpec]:
    return build_specs(load_bookings(BOOKINGS_PATH), random.Random(1))


def echo(spec: MessageSpec) -> CustomerMessage:
    return CustomerMessage(
        id=spec.id,
        pnr=spec.booking.pnr,
        channel=spec.channel,
        language=spec.language,
        text="Hola",
        expected_type=spec.expected_type,
    )


def test_specs_have_the_requested_mix() -> None:
    specs = make_specs()
    assert len(specs) == 40
    genuine = Counter(s.expected_type for s in specs if not s.adversarial)
    assert genuine == {"change": 12, "refund": 12, "baggage": 8, "other": 4}
    assert sum(s.adversarial for s in specs) == 4
    assert sum(s.extra_request is not None for s in specs) == 5
    assert len({s.booking.pnr for s in specs}) == 40
    assert all(s.extra_request != s.expected_type for s in specs)


def test_specs_are_reproducible() -> None:
    assert make_specs() == make_specs()


def test_batches_have_ten_messages() -> None:
    batches = split_batches(make_specs(), BATCH_SIZE)
    assert [len(batch) for batch in batches] == [10, 10, 10, 10]


def test_prompt_lists_every_spec() -> None:
    specs = make_specs()[:3]
    prompt = build_prompt(specs)
    assert all(spec.id in prompt and spec.booking.pnr in prompt for spec in specs)


def test_check_batch_accepts_matching_messages() -> None:
    specs = make_specs()[:2]
    check_batch(specs, [echo(spec) for spec in specs])


def test_check_batch_rejects_a_changed_pnr() -> None:
    specs = make_specs()[:2]
    messages = [echo(spec) for spec in specs]
    messages[1] = messages[1].model_copy(update={"pnr": "ZZZZZZ"})
    with pytest.raises(LLMError):
        check_batch(specs, messages)


def test_check_batch_rejects_a_missing_message() -> None:
    specs = make_specs()[:2]
    with pytest.raises(LLMError):
        check_batch(specs, [echo(specs[0])])


def test_write_messages_writes_one_line_each(tmp_path: Path) -> None:
    specs = make_specs()[:2]
    path = tmp_path / "messages.jsonl"
    write_messages(path, [echo(spec) for spec in specs])
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2
