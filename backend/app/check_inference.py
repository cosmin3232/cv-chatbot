"""A real inference probe using the selected provider, without sending CV data."""

import asyncio
import sys

import httpx

from .claude import ClaudeDeclined, Meter, ask_claude, create_client
from .config import Settings
from .inference import InferenceError, generate


async def check() -> None:
    settings = Settings()
    messages = [{"role": "user", "content": "Reply with exactly: worker ready"}]
    print(f"Testing {settings.inference_provider} with {settings.chat_model}; a cold start may take several minutes.")
    if settings.inference_provider == "anthropic":
        async with create_client(settings) as claude:
            content = await ask_claude(claude, settings, Meter(), "chat", system="Follow the instruction exactly.",
                                       messages=messages, output_config={"effort": "low"},
                                       timeout=settings.chat_timeout_seconds)
        return check_answer(content)
    async with httpx.AsyncClient() as client:
        result = await generate(
            client, settings, messages=messages,
            options={"temperature": 0, "num_ctx": settings.job_match_context_tokens, "num_predict": 32},
            timeout=settings.chat_timeout_seconds,
        )
    check_answer(result.get("message", {}).get("content", ""))


def check_answer(content) -> None:
    if not isinstance(content, str) or content.strip().lower().strip(".\"'!") != "worker ready":
        raise ValueError("The probe returned an unexpected answer; inspect worker/model configuration.")
    print("Inference probe passed: worker ready")


if __name__ == "__main__":
    try:
        asyncio.run(check())
    except (InferenceError, ClaudeDeclined, httpx.HTTPError, TimeoutError, ValueError, AttributeError):
        print("Inference probe failed. Check backend provider settings, model availability, and worker logs.", file=sys.stderr)
        sys.exit(1)
