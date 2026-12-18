from collections.abc import Callable
from decimal import Decimal
from enum import StrEnum

import anthropic
from anthropic.types import Message, MessageParam, OutputConfigParam, Usage
from pydantic import BaseModel, ValidationError

from faredesk.config import Settings
from faredesk.pricing import estimate_cost, get_price


class Effort(StrEnum):
    """How much work the model puts into an answer."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class AskResult(BaseModel):
    """Answer to a single prompt."""

    text: str
    stop_reason: str | None
    usage: Usage
    cost_usd: Decimal


class LLMError(Exception):
    """A request to the model could not be completed."""


def extract_text(message: Message) -> str:
    """Join the text blocks of a response, skipping thinking and any other block type."""
    return "".join(block.text for block in message.content if block.type == "text")


def stop_warning(stop_reason: str | None) -> str | None:
    """Return a warning for stop reasons that mean the answer is missing or incomplete."""
    if stop_reason == "max_tokens":
        return "The answer was cut off at the token limit. Try a larger --max-tokens."
    if stop_reason == "refusal":
        return "The model refused to answer this request."
    return None


def to_llm_error(error: anthropic.APIError) -> LLMError:
    """Turn an SDK error into an LLMError with a message for the user."""
    if isinstance(error, anthropic.RateLimitError):
        return LLMError(f"Rate limit reached, try again later: {error.message}")
    if isinstance(error, anthropic.APIConnectionError):
        return LLMError(f"Could not connect to the API: {error.message}")
    if isinstance(error, anthropic.APIStatusError):
        return LLMError(f"API error {error.status_code}: {error.message}")
    return LLMError(f"API error: {error.message}")


def get_client() -> anthropic.Anthropic:
    """Build a client with the API key from the environment or the .env file."""
    settings = Settings()  # pyright: ignore[reportCallIssue]  # values come from the environment
    return anthropic.Anthropic(api_key=settings.anthropic_api_key.get_secret_value())


def get_async_client() -> anthropic.AsyncAnthropic:
    """Build an async client with the API key from the environment or the .env file."""
    settings = Settings()  # pyright: ignore[reportCallIssue]  # values come from the environment
    return anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key.get_secret_value())


def ask(
    prompt: str,
    model: str,
    max_tokens: int,
    effort: Effort,
    stream: bool,
    on_text: Callable[[str], None] | None = None,
) -> AskResult:
    """Send one prompt to the model.

    With stream=True, on_text receives each piece of text as soon as it arrives.
    Raises ValueError for a model without a price and LLMError if the request fails.
    """
    get_price(model)  # Fail before paying for a request whose cost cannot be computed.
    messages: list[MessageParam] = [{"role": "user", "content": prompt}]
    output_config: OutputConfigParam = {"effort": effort.value}

    try:
        client = get_client()
        if stream:
            with client.messages.stream(
                model=model,
                max_tokens=max_tokens,
                messages=messages,
                output_config=output_config,
            ) as message_stream:
                for text in message_stream.text_stream:
                    if on_text is not None:
                        on_text(text)
                message = message_stream.get_final_message()
        else:
            message = client.messages.create(
                model=model,
                max_tokens=max_tokens,
                messages=messages,
                output_config=output_config,
            )
    except ValidationError as error:
        raise LLMError(f"Invalid settings: {error}") from error
    except anthropic.APIError as error:
        raise to_llm_error(error) from error

    return AskResult(
        text=extract_text(message),
        stop_reason=message.stop_reason,
        usage=message.usage,
        cost_usd=estimate_cost(model, message.usage),
    )
