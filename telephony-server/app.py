"""Telephony server: codec path, detector, registry client, verdict events."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger

from typing import Any

from detector import detector_status, load_detector
from events import event_hub
from media import handle_media
from settings import AUDIOSEAL_DETECTOR_MODEL, AUDIOSEAL_DEVICE, DEFAULT_PATH


def _configure_logging() -> None:
    logger.remove()
    logger.add(sys.stderr, level="INFO")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    try:
        logger.info(
            "Telephony server: preloading AudioSeal DETECTOR (decoder) model={} device={}",
            AUDIOSEAL_DETECTOR_MODEL,
            AUDIOSEAL_DEVICE,
        )
        await asyncio.to_thread(load_detector, AUDIOSEAL_DETECTOR_MODEL, AUDIOSEAL_DEVICE)
        logger.info(
            "Telephony server: AudioSeal DETECTOR ready {}",
            detector_status(),
        )
    except Exception as exc:
        logger.error("AudioSeal DETECTOR preload failed: {}", exc)
    logger.info("Telephony server ready")
    yield


app = FastAPI(title="Kavach Telephony Server", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health() -> dict[str, Any]:
    status = detector_status()
    return {
        "status": "ok" if status["loaded"] else "degraded",
        "audioseal_detector": status,
        "path_default": DEFAULT_PATH,
    }


@app.websocket("/v1/media/{call_id}")
async def media_ws(websocket: WebSocket, call_id: str) -> None:
    call_id = call_id.strip()
    sample_rate = int(websocket.query_params.get("sample_rate") or "16000")
    path = (websocket.query_params.get("path") or DEFAULT_PATH).strip() or DEFAULT_PATH
    await websocket.accept()
    await handle_media(websocket, call_id, sample_rate=sample_rate, path=path)


@app.websocket("/v1/calls/{call_id}/events")
async def events_ws(websocket: WebSocket, call_id: str) -> None:
    call_id = call_id.strip()
    if not call_id:
        await websocket.close(code=1008, reason="call_id required")
        return
    await websocket.accept()
    queue = await event_hub.subscribe(call_id)
    logger.info("Events subscribed call_id={}", call_id)

    async def pump() -> None:
        while True:
            message = await queue.get()
            await websocket.send_text(message)

    pump_task = asyncio.create_task(pump())
    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break
    except WebSocketDisconnect:
        logger.info("Events disconnected call_id={}", call_id)
    finally:
        pump_task.cancel()
        try:
            await pump_task
        except asyncio.CancelledError:
            pass
        await event_hub.unsubscribe(call_id, queue)


_configure_logging()
