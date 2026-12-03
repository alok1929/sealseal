"""Bank server: registry API + AudioSeal writer media bridge."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger
from pydantic import BaseModel, Field

from db import close_client
from media import handle_agent_media
from registry import (
    close_session,
    ensure_bank,
    file_exception,
    open_session,
    resolve_session,
)
from settings import AUDIOSEAL_DEVICE, AUDIOSEAL_MODEL
from writer import generator_status, load_generator


def _configure_logging() -> None:
    logger.remove()
    logger.add(sys.stderr, level="INFO")


class OpenSessionRequest(BaseModel):
    call_id: str | None = None


class ResolveRequest(BaseModel):
    bits: list[int] = Field(min_length=16, max_length=16)
    score: float
    window_ms: float = 1000.0
    path: str = "g711_alaw"


class ExceptionRequest(BaseModel):
    score: float
    bits: list[int] | None = None
    calling: str | None = None
    called: str | None = None


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await ensure_bank()
    try:
        logger.info(
            "Bank server: preloading AudioSeal ENCODER model={} device={}",
            AUDIOSEAL_MODEL,
            AUDIOSEAL_DEVICE,
        )
        await asyncio.to_thread(load_generator, AUDIOSEAL_MODEL, AUDIOSEAL_DEVICE)
        logger.info("Bank server: AudioSeal ENCODER ready {}", generator_status())
    except Exception as exc:
        logger.error("AudioSeal ENCODER preload failed: {}", exc)
    logger.info("Bank server ready")
    yield
    await close_client()


app = FastAPI(title="Kavach Bank Server", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health() -> dict[str, Any]:
    status = generator_status()
    return {
        "status": "ok" if status["loaded"] else "degraded",
        "audioseal_encoder": status,
    }


@app.post("/sessions")
async def sessions_open(body: OpenSessionRequest | None = None) -> dict[str, Any]:
    call_id = body.call_id if body else None
    return await open_session(call_id=call_id)


@app.post("/sessions/{call_id}/resolve")
async def sessions_resolve(call_id: str, body: ResolveRequest) -> dict[str, Any]:
    call_id = call_id.strip()
    if not call_id:
        raise HTTPException(status_code=400, detail="call_id required")
    return await resolve_session(
        call_id,
        bits=body.bits,
        score=body.score,
        window_ms=body.window_ms,
        path=body.path,
    )


@app.post("/sessions/{call_id}/close")
async def sessions_close(call_id: str) -> dict[str, Any]:
    call_id = call_id.strip()
    if not call_id:
        raise HTTPException(status_code=400, detail="call_id required")
    return await close_session(call_id)


@app.post("/sessions/{call_id}/exception")
async def sessions_exception(call_id: str, body: ExceptionRequest) -> dict[str, Any]:
    call_id = call_id.strip()
    if not call_id:
        raise HTTPException(status_code=400, detail="call_id required")
    return await file_exception(
        call_id,
        score=body.score,
        bits=body.bits,
        calling=body.calling,
        called=body.called,
    )


@app.websocket("/v1/media/{call_id}")
async def media_ws(websocket: WebSocket, call_id: str) -> None:
    call_id = call_id.strip()
    sample_rate = int(websocket.query_params.get("sample_rate") or "16000")
    await websocket.accept()
    await handle_agent_media(websocket, call_id, sample_rate)


_configure_logging()
