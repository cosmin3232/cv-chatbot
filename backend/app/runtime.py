"""Shared knowledge, throttling and Ollama error handling for all agent routes."""

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
from ipaddress import IPv6Address, IPv6Network, ip_address
import logging
import sqlite3
from time import monotonic
from typing import Literal

import httpx
from fastapi import HTTPException, Request

from .knowledge import load_knowledge
from .inference import InferenceError

logger = logging.getLogger(__name__)
RequestKind = Literal["chat", "job_match"]
# Charged until the first Claude call replaces it, in case the process stops meanwhile.
CLAUDE_RESERVE_DOLLARS = 0.7


@dataclass
class Meter:
    """What one request has spent with a provider that bills in dollars."""
    dollars: float = 0


def visitor_address(request: Request) -> str:
    """The peer address; behind a proxy, Uvicorn sets it from trusted forwarding headers."""
    host = request.client.host if request.client else "unknown"
    try:
        address = ip_address(host)
    except ValueError:
        return host
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        # One connection usually owns a whole /64, so changing address inside it is free.
        return str(IPv6Network((int(address), 64), strict=False))
    return str(address)


def enforce_rate_limit(request: Request):
    state = request.app.state
    config = state.settings
    now = monotonic()
    visitors = state.requests
    expired = [key for key, entries in visitors.items() if not entries or entries[-1] <= now - 60]
    for key in expired:
        del visitors[key]
    address = visitor_address(request)
    if address not in visitors and len(visitors) >= 10000:
        raise HTTPException(429, "Too many visitors. Please try again later.")
    entries = visitors.setdefault(address, deque())
    while entries and entries[0] <= now - 60:
        entries.popleft()
    if len(entries) >= config.requests_per_minute:
        raise HTTPException(429, "Too many requests. Please try again in a minute.", headers={"Retry-After": "60"})
    entries.append(now)


async def _usage(method, *args):
    """Without a working record, refuse the request rather than risk unlimited use."""
    try:
        return await asyncio.to_thread(method, *args)
    except sqlite3.Error as exc:
        logger.exception("Could not read or record today's usage")
        raise HTTPException(503, "Usage limits could not be checked. Please try again later.") from exc


async def enforce_upload_limits(request: Request):
    config, store = request.app.state.settings, request.app.state.usage_store
    uploads, all_uploads, _, _ = await _usage(store.used_today, visitor_address(request), "upload")
    if uploads >= config.daily_uploads_per_visitor:
        raise HTTPException(429, f"You have reached today's limit of {config.daily_uploads_per_visitor} uploads. "
                                 "You can still paste the job description as text.")
    if all_uploads >= config.daily_uploads_total:
        raise HTTPException(429, "Uploads have reached their limit for today. You can still paste the job description as text.")


async def record_upload(request: Request):
    """Call before extracting and while holding document_lock, so the check above stays valid."""
    await _usage(request.app.state.usage_store.start, visitor_address(request), "upload")


async def enforce_daily_limits(request: Request, kind: RequestKind):
    config = request.app.state.settings
    provider = config.provider_for(kind)
    if provider == "ollama":
        return
    requests, _, gpu_seconds, dollars = await _usage(
        request.app.state.usage_store.used_today, visitor_address(request), kind)
    allowed, label = {
        "chat": (config.daily_chats_per_visitor, "questions"),
        "job_match": (config.daily_job_matches_per_visitor, "job analyses"),
    }[kind]
    if requests >= allowed:
        raise HTTPException(429, f"You have reached today's limit of {allowed} {label}. Please come back tomorrow.")
    if provider == "anthropic" and dollars >= config.daily_claude_dollars:
        raise HTTPException(429, "Job analysis has reached its usage limit for today. Please come back tomorrow.")
    if provider == "runpod" and gpu_seconds >= config.daily_gpu_minutes * 60:
        raise HTTPException(429, "The assistant has reached its usage limit for today. Please come back tomorrow.")


@asynccontextmanager
async def metered_inference(request: Request, kind: RequestKind):
    """Record one billed request. Use inside agent_session, whose lock keeps the check valid."""
    config = request.app.state.settings
    provider, meter = config.provider_for(kind), Meter()
    if provider == "ollama":
        yield meter
        return
    store = request.app.state.usage_store
    longest = config.chat_timeout_seconds if kind == "chat" else config.job_match_timeout_seconds
    reserved = ((0, CLAUDE_RESERVE_DOLLARS) if provider == "anthropic" else (longest + config.runpod_idle_seconds, 0))
    usage_id = await _usage(store.start, visitor_address(request), kind, *reserved)
    started = monotonic()
    try:
        yield meter
    finally:
        # Failed requests count too: they can cost just as much.
        seconds = monotonic() - started + config.runpod_idle_seconds if provider == "runpod" else 0
        try:
            await asyncio.shield(asyncio.to_thread(store.finish, usage_id, seconds, meter.dollars))
        except sqlite3.Error:
            logger.exception("Could not record usage; the reserved amount stays charged")


@asynccontextmanager
async def agent_session(request: Request, kind: RequestKind):
    state = request.app.state
    config = state.settings
    enforce_rate_limit(request)
    try:
        knowledge = await asyncio.to_thread(load_knowledge, config.resolved_knowledge_path)
    except ValueError as exc:
        raise HTTPException(503, str(exc)) from exc

    # Claude does not use the GPU, so an analysis there never blocks chat.
    lock = state.claude_lock if config.provider_for(kind) == "anthropic" else state.agent_lock
    if lock.locked():
        raise HTTPException(503, "The agent is busy. Please try again shortly.", headers={"Retry-After": "3"})
    async with lock:
        await enforce_daily_limits(request, kind)
        try:
            yield knowledge
        except InferenceError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
        except (httpx.TimeoutException, TimeoutError) as exc:
            raise HTTPException(504, "The agent took too long to respond. Please try again.") from exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise HTTPException(503, "The configured model is unavailable. Ask the owner to pull it in Ollama.") from exc
            raise HTTPException(502, "Ollama could not complete the request.") from exc
        except httpx.RequestError as exc:
            provider = "Runpod" if config.inference_provider == "runpod" else "Ollama"
            raise HTTPException(503, f"{provider} is unavailable. Please try again later.") from exc
        except (ValueError, TypeError, AttributeError) as exc:
            raise HTTPException(502, "The agent returned an invalid or unverifiable answer. Please try again.") from exc
