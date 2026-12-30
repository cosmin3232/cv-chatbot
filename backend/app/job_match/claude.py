"""Job analysis through Anthropic's hosted Claude models, with the cost of every call recorded."""

import json
import logging

import anthropic
from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient, transform_schema

from ..config import Settings
from ..inference import InferenceError
from ..runtime import Meter
from .service import Model

logger = logging.getLogger(__name__)

# Includes the model's thinking as well as the JSON answer for 25 requirements.
MAX_TOKENS = 32000
# US dollars per million input and output tokens: https://platform.claude.com/docs/en/about-claude/pricing
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50),  # For prompts up to 100,000 tokens; ours are far smaller.
    "claude-sonnet-5-6": (2.0, 10.0),
    "claude-opus-5-6": (4.0, 20.0),
}
# A fallback model can answer instead. Charge the highest price it could have.
UNKNOWN_PRICE = (5.0, 25.0)


def create_client(settings: Settings, http_client: DefaultAsyncHttpxClient | None = None) -> AsyncAnthropic | None:
    if settings.job_match_provider != "anthropic":
        return None
    # The SDK requires an explicit timeout for large non-streaming requests like these.
    return AsyncAnthropic(api_key=settings.anthropic_api_key.get_secret_value(),
                          timeout=settings.job_match_timeout_seconds, http_client=http_client)


def call_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    input_price, output_price = PRICES.get(model, UNKNOWN_PRICE)
    return (input_tokens * input_price + output_tokens * output_price) / 1_000_000


class ClaudeAnalyst:
    """The same call contract as service.structured_call."""

    def __init__(self, client: AsyncAnthropic, settings: Settings, meter: Meter):
        self.client, self.model, self.meter = client, settings.claude_model, meter

    async def __call__(self, schema: type[Model], system: str, data: dict, correction: str | None = None) -> Model:
        content = json.dumps(data, ensure_ascii=False)
        if correction:
            content += "\n\n" + correction
        # Charge the maximum until the real usage is known. A token is at least one byte.
        limit = call_cost(self.model, len((system + content).encode()) + 5000, MAX_TOKENS)
        self.meter.dollars += limit
        # Haiku has no server-side fallback for requests its safety filters decline.
        fallback = {} if "haiku" in self.model else {
            "betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
        try:
            response = await self.client.beta.messages.create(
                model=self.model, max_tokens=MAX_TOKENS, system=system,
                messages=[{"role": "user", "content": content}],
                output_config={"effort": "medium",
                               "format": {"type": "json_schema", "schema": transform_schema(schema)}},
                **fallback,
            )
        except anthropic.APITimeoutError as exc:
            raise TimeoutError("Claude took too long") from exc
        except anthropic.APIConnectionError as exc:
            raise InferenceError("The analysis service is unavailable. Please try again later.", 503) from exc
        except anthropic.APIStatusError as exc:
            self.meter.dollars -= limit  # Rejected requests are not billed.
            logger.error("Claude rejected a job analysis: HTTP %s, %s, request %s", exc.status_code, exc.type, exc.request_id)
            if exc.status_code == 429 or exc.status_code >= 500:
                raise InferenceError("The analysis service is busy. Please try again shortly.", 503) from exc
            raise InferenceError("The analysis service is not configured correctly. Please contact the owner.", 503) from exc
        self.meter.dollars += call_cost(
            response.model, response.usage.input_tokens, response.usage.output_tokens) - limit
        if response.stop_reason == "refusal":
            raise InferenceError("This job description could not be analyzed. Please try a different one.")
        if response.stop_reason != "end_turn":
            raise ValueError(f"Incomplete Claude response: {response.stop_reason}")
        text = [block.text for block in response.content if block.type == "text"]
        if not text:
            raise ValueError("Claude returned no answer")
        return schema.model_validate_json(text[-1])
