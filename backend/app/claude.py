"""Calls to Anthropic's hosted Claude models, with the cost of every call recorded."""

from dataclasses import dataclass
import logging

import anthropic
from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient

from .config import Settings
from .inference import InferenceError

logger = logging.getLogger(__name__)

# These include the model's thinking. A report can cover 40 requirements.
MAX_TOKENS = {"chat": 4000, "job_match": 32000}
# US dollars per million input and output tokens: https://platform.claude.com/docs/en/about-claude/pricing
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50),  # For prompts up to 100,000 tokens; ours are far smaller.
    "claude-sonnet-5-6": (2.0, 10.0),
    "claude-opus-5-6": (4.0, 20.0),
}
# A fallback model can answer instead. Charge the highest price it could have.
UNKNOWN_PRICE = (5.0, 25.0)


@dataclass
class Meter:
    """What one request has spent with a provider that bills in dollars."""
    dollars: float = 0


class ClaudeDeclined(Exception):
    """A safety filter declined the request."""


def create_client(settings: Settings, http_client: DefaultAsyncHttpxClient | None = None) -> AsyncAnthropic | None:
    if not settings.uses_claude:
        return None
    # The SDK requires an explicit timeout for large non-streaming requests such as job analysis.
    return AsyncAnthropic(api_key=settings.anthropic_api_key.get_secret_value(),
                          timeout=settings.job_match_timeout_seconds, http_client=http_client)


def call_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    input_price, output_price = PRICES.get(model, UNKNOWN_PRICE)
    return (input_tokens * input_price + output_tokens * output_price) / 1_000_000


def reserve_dollars(settings: Settings, kind: str) -> float:
    """Charged until a request finishes, in case the process stops meanwhile."""
    return call_cost(settings.claude_model, 50_000, MAX_TOKENS[kind])


async def ask_claude(
    client: AsyncAnthropic, settings: Settings, meter: Meter, kind: str, *,
    system: str, messages: list[dict], output_config: dict, timeout: float,
) -> str:
    """Return the answer's text. Raises ValueError for unusable output."""
    model, max_tokens = settings.claude_model, MAX_TOKENS[kind]
    # Charge the maximum until the real usage is known. A token is at least one byte.
    size = len(system.encode()) + sum(len(message["content"].encode()) for message in messages)
    limit = call_cost(model, size + 5000, max_tokens)
    meter.dollars += limit
    # Haiku has no server-side fallback for requests its safety filters decline.
    fallback = {} if "haiku" in model else {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    try:
        response = await client.beta.messages.create(
            model=model, max_tokens=max_tokens, system=system, messages=messages,
            output_config=output_config, timeout=timeout, **fallback)
    except anthropic.APITimeoutError as exc:
        raise TimeoutError("Claude took too long") from exc
    except anthropic.APIConnectionError as exc:
        raise InferenceError("The AI service is unavailable. Please try again later.", 503) from exc
    except anthropic.APIStatusError as exc:
        meter.dollars -= limit  # Rejected requests are not billed.
        logger.error("Claude rejected a %s request: HTTP %s, %s, request %s", kind, exc.status_code, exc.type, exc.request_id)
        if exc.status_code == 429 or exc.status_code >= 500:
            raise InferenceError("The AI service is busy. Please try again shortly.", 503) from exc
        raise InferenceError("The AI service is not configured correctly. Please contact the owner.", 503) from exc
    meter.dollars += call_cost(response.model, response.usage.input_tokens, response.usage.output_tokens) - limit
    if response.stop_reason == "refusal":
        raise ClaudeDeclined
    if response.stop_reason != "end_turn":
        raise ValueError(f"Incomplete Claude response: {response.stop_reason}")
    text = [block.text for block in response.content if block.type == "text"]
    if not text or not text[-1].strip():
        raise ValueError("Claude returned no answer")
    return text[-1].strip()
