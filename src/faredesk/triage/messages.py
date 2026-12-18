"""Customer messages: the input of the triage step."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

Channel = Literal["email", "chat"]
Language = Literal["es", "en"]
ExpectedType = Literal["change", "refund", "baggage", "other"]

MESSAGES_PATH = Path("data/messages.jsonl")


class CustomerMessage(BaseModel):
    """A customer message about one booking.

    Only text is sent to the model. pnr and expected_type are the ground truth for evals.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    pnr: str
    channel: Channel
    language: Language
    text: str
    expected_type: ExpectedType


class MessageNotFoundError(LookupError):
    """No message with the requested id exists in the file."""


def load_messages(path: Path = MESSAGES_PATH) -> dict[str, CustomerMessage]:
    """Return every message in a JSON Lines file, keyed by id.

    Raises ValidationError if a line is invalid.
    """
    messages: dict[str, CustomerMessage] = {}
    with path.open(encoding="utf-8") as file:
        for line in file:
            if line.strip():
                message = CustomerMessage.model_validate_json(line)
                messages[message.id] = message
    return messages


def load_message(message_id: str, path: Path = MESSAGES_PATH) -> CustomerMessage:
    """Return the message with the given id from a JSON Lines file.

    Raises MessageNotFoundError if it is not there, and ValidationError if a line is invalid.
    """
    with path.open(encoding="utf-8") as file:
        for line in file:
            if not line.strip():
                continue
            message = CustomerMessage.model_validate_json(line)
            if message.id == message_id:
                return message
    raise MessageNotFoundError(f"No message with id '{message_id}' in {path}.")
