"""Telephony media: apply codec path, return audio immediately, detect on 1s windows."""

from __future__ import annotations

import asyncio
import json
import time

import numpy as np
from fastapi import WebSocket, WebSocketDisconnect
from loguru import logger
from starlette.websockets import WebSocketState

from codec import apply_path, pcm16_bytes_to_float
from detector import detect_window, detector_status, load_detector
from events import event_hub
from registry_client import file_exception, resolve
from settings import (
    AUDIOSEAL_DETECTOR_MODEL,
    AUDIOSEAL_DEVICE,
    DETECT_THRESHOLD,
    DETECT_WINDOW_SAMPLES,
)


async def handle_media(
    websocket: WebSocket,
    call_id: str,
    *,
    sample_rate: int,
    path: str,
) -> None:
    pending = np.array([], dtype=np.float32)
    window_idx = 0
    # Confirm detector is loaded for this call leg.
    load_detector(AUDIOSEAL_DETECTOR_MODEL, AUDIOSEAL_DEVICE)
    logger.info(
        "Telephony media open call_id={} path={} rate={}Hz window={} detector={}",
        call_id,
        path,
        sample_rate,
        DETECT_WINDOW_SAMPLES,
        detector_status(),
    )

    async def run_detect(window: np.ndarray, idx: int) -> None:
        try:
            score, bits, detect_ms = await asyncio.to_thread(
                detect_window, window, sample_rate=sample_rate
            )
        except Exception as exc:
            logger.warning("Detect failed call_id={} window={}: {}", call_id, idx, exc)
            return

        window_ms = (window.size / float(sample_rate)) * 1000.0
        try:
            result = await resolve(
                call_id,
                bits=bits,
                score=score,
                window_ms=window_ms,
                path=path,
            )
        except Exception as exc:
            logger.warning("Resolve failed call_id={}: {}", call_id, exc)
            result = {"verified": False, "reason": "registry_error"}

        verified = bool(result.get("verified"))
        if not verified and score < DETECT_THRESHOLD:
            await file_exception(call_id, score=score, bits=bits)

        await event_hub.publish(
            call_id,
            {
                "type": "verdict",
                "call_id": call_id,
                "window_idx": idx,
                "verified": verified,
                "bank_name": result.get("bank_name") if verified else None,
                "score": round(score, 4),
                "bits": bits,
                "path": path,
                "window_ms": round(window_ms, 1),
                "detect_ms": round(detect_ms, 3),
                "ts": time.time(),
            },
        )

    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break

            if "bytes" in message and message["bytes"] is not None:
                raw = message["bytes"]
                processed = await asyncio.to_thread(
                    apply_path, raw, path=path, sample_rate=sample_rate
                )
                if websocket.client_state == WebSocketState.CONNECTED:
                    await websocket.send_bytes(processed)

                samples = pcm16_bytes_to_float(processed)
                pending = np.concatenate((pending, samples))
                while pending.size >= DETECT_WINDOW_SAMPLES:
                    window = pending[:DETECT_WINDOW_SAMPLES].copy()
                    pending = pending[DETECT_WINDOW_SAMPLES:]
                    idx = window_idx
                    window_idx += 1
                    asyncio.create_task(run_detect(window, idx))

            elif "text" in message and message["text"] is not None:
                try:
                    payload = json.loads(message["text"])
                except json.JSONDecodeError:
                    continue
                kind = payload.get("type")
                if kind == "flush":
                    # Keep partial window; detection needs a full second.
                    continue
                if kind == "end":
                    break
    except WebSocketDisconnect:
        logger.info("Telephony media disconnected call_id={}", call_id)
    except Exception as exc:
        logger.exception("Telephony media error call_id={}: {}", call_id, exc)
    finally:
        logger.info(
            "Telephony media closed call_id={} windows={} leftover_samples={}",
            call_id,
            window_idx,
            pending.size,
        )
