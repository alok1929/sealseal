"""AudioSeal lab — single FastAPI app (voice WS + telemetry)."""

from __future__ import annotations

# Before pipecat / Deepgram TTS (NLTK punkt_tab).
from nltk_setup import init_nltk

init_nltk()

import sys
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger

load_dotenv()

from audioseal_routes import router as audioseal_router
from audioseal_settings import AudioSealSettings
from bot import run_bot
from config import require_keys
from diagnostics import init_writer, register_call
from settings_snapshot import capture_settings
from detector import preload_audioseal_detector
from watermark import preload_audioseal_generator


def _configure_logging() -> None:
    logger.remove()
    logger.add(sys.stderr, level="INFO")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    init_writer()
    settings = AudioSealSettings.from_env()
    warmed = False
    await preload_audioseal_detector(settings)
    if settings.enabled:
        logger.info(
            "AudioSeal ON model={} device={} alpha={}",
            settings.model_card,
            settings.device,
            settings.alpha,
        )
        await preload_audioseal_generator(settings)
        warmed = True
    else:
        logger.info("AudioSeal disabled (AUDIOSEAL_ENABLED=0)")
    capture_settings(model_warmed=warmed)
    yield


app = FastAPI(title="AudioSeal Lab", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(audioseal_router)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.websocket("/ws")
async def voice_ws(websocket: WebSocket) -> None:
    call_id = (websocket.query_params.get("call_id") or "").strip() or str(uuid.uuid4())
    await websocket.accept()
    register_call(call_id)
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