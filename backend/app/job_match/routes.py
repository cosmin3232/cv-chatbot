import asyncio
from functools import partial

from fastapi import APIRouter, HTTPException, Request

from ..runtime import agent_session, metered_inference
from .claude import ClaudeAnalyst
from .models import JobMatchRequest, JobMatchResponse
from .service import TooManyRequirements, analyze_job_match, structured_call

router = APIRouter(prefix="/api", tags=["Job match"])


@router.post("/job-match", response_model=JobMatchResponse)
async def job_match(payload: JobMatchRequest, request: Request):
    state = request.app.state
    async with agent_session(request, "job_match") as knowledge:
        try:
            # Includes extraction, comparison, and any correction attempts.
            async with (metered_inference(request, "job_match") as meter,
                        asyncio.timeout(state.settings.job_match_timeout_seconds)):
                call = (ClaudeAnalyst(state.claude, state.settings, meter)
                        if state.settings.provider_for("job_match") == "anthropic"
                        else partial(structured_call, state.client, state.settings))
                return await analyze_job_match(call, payload.jobDescription, knowledge)
        except TooManyRequirements as exc:
            raise HTTPException(422, str(exc)) from exc
