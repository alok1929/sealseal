"""Framewise agent — voice WebSocket only."""

from __future__ import annotations

from nltk_setup import init_nltk

init_nltk()

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger

load_dotenv()

from bot import run_bot
from config import require_keys


def _configure_logging() -> None:
    logger.remove()
    logger.add(sys.stderr, level="INFO")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    logger.info("Framewise agent ready")
    yield


app = FastAPI(title="Framewise Agent", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.websocket("/ws")
async def voice_ws(websocket: WebSocket) -> None:
    call_id = (websocket.query_params.get("call_id") or "").strip()
    if not call_id:
        await websocket.close(code=1008, reason="call_id required")
        return
    await websocket.accept()
    logger.info("Voice WS accepted call_id={}", call_id)
    try:
        require_keys()
    except RuntimeError as exc:
        await websocket.close(code=1011, reason=str(exc)[:120])
        logger.error("{}", exc)
        return
    try:
        await run_bot(websocket, call_id=call_id)
    except WebSocketDisconnect:
        logger.info("Voice WS disconnected call_id={}", call_id)
    except Exception as exc:
        logger.exception("Voice pipeline error call_id={}: {}", call_id, exc)


_configure_logging()
