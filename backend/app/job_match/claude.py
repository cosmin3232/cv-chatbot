"""Job analysis with Claude, under the same call contract as service.structured_call."""

import json

from anthropic import AsyncAnthropic, transform_schema

from ..claude import ClaudeDeclined, Meter, ask_claude
from ..config import Settings
from ..inference import InferenceError
from .service import Model


class ClaudeAnalyst:
    def __init__(self, client: AsyncAnthropic, settings: Settings, meter: Meter):
        self.client, self.settings, self.meter = client, settings, meter

    async def __call__(self, schema: type[Model], system: str, data: dict, correction: str | None = None) -> Model:
        content = json.dumps(data, ensure_ascii=False)
        if correction:
            content += "\n\n" + correction
        try:
            text = await ask_claude(
                self.client, self.settings, self.meter, "job_match", system=system,
                messages=[{"role": "user", "content": content}],
                output_config={"effort": "medium",
                               "format": {"type": "json_schema", "schema": transform_schema(schema)}},
                timeout=self.settings.job_match_timeout_seconds)
        except ClaudeDeclined:
            raise InferenceError("This job description could not be analyzed. Please try a different one.") from None
        return schema.model_validate_json(text)
