"""Bank media bridge: agent TTS in, watermark, forward to telephony, return post-codec."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import websockets
from fastapi import WebSocket, WebSocketDisconnect
from loguru import logger
from starlette.websockets import WebSocketState

from registry import get_session_bits
from settings import DEFAULT_TELEPHONY_PATH, TELEPHONY_MEDIA_URL
from writer import CallWatermarker


async def handle_agent_media(websocket: WebSocket, call_id: str, sample_rate: int) -> None:
    bits = await get_session_bits(call_id)
    if bits is None:
        await websocket.send_text(
            json.dumps({"type": "error", "detail": "no live session for call_id"})
        )
        await websocket.close(code=1008)
        return

    watermarker = CallWatermarker(bits, sample_rate=sample_rate)
    path = DEFAULT_TELEPHONY_PATH
    tel_url = f"{TELEPHONY_MEDIA_URL}/{call_id}?sample_rate={sample_rate}&path={path}"
    logger.info("Bank media open call_id={} telephony={}", call_id, tel_url)

    tel_ws: Any | None = None
    relay_task: asyncio.Task[None] | None = None

    async def relay_telephony_to_agent() -> None:
        assert tel_ws is not None
        try:
            async for message in tel_ws:
                if websocket.client_state != WebSocketState.CONNECTED:
                    break
                if isinstance(message, bytes):
                    await websocket.send_bytes(message)
                elif isinstance(message, str):
                    await websocket.send_text(message)
        except websockets.ConnectionClosed:
            logger.info("Telephony media closed call_id={}", call_id)
        except Exception as exc:
            logger.warning("Telephony relay error call_id={}: {}", call_id, exc)

    try:
        tel_ws = await websockets.connect(tel_url, max_size=8 * 1024 * 1024)
        relay_task = asyncio.create_task(relay_telephony_to_agent())

        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break
            if "bytes" in message and message["bytes"] is not None:
                stamped = await asyncio.to_thread(watermarker.ingest, message["bytes"])
                if stamped and tel_ws is not None:
                    await tel_ws.send(stamped)
            elif "text" in message and message["text"] is not None:
                try:
                    payload = json.loads(message["text"])
                except json.JSONDecodeError:
                    continue
                kind = payload.get("type")
                if kind == "flush":
                    stamped = await asyncio.to_thread(watermarker.flush)
                    if stamped and tel_ws is not None:
                        await tel_ws.send(stamped)
                    if tel_ws is not None:
                        await tel_ws.send(json.dumps({"type": "flush"}))
                elif kind == "end":
                    stamped = await asyncio.to_thread(watermarker.close)
                    if stamped and tel_ws is not None:
                        await tel_ws.send(stamped)
                    if tel_ws is not None:
                        await tel_ws.send(json.dumps({"type": "end"}))
                    break
    except WebSocketDisconnect:
        logger.info("Agent media disconnected call_id={}", call_id)
    except Exception as exc:
        logger.exception("Bank media error call_id={}: {}", call_id, exc)
        try:
            await websocket.send_text(json.dumps({"type": "error", "detail": str(exc)}))
        except Exception:
            pass
    finally:
        try:
            await asyncio.to_thread(watermarker.close)
        except Exception:
            pass
        if relay_task is not None:
            relay_task.cancel()
            try:
                await relay_task
            except asyncio.CancelledError:
                pass
        if tel_ws is not None:
            try:
                await tel_ws.close()
            except Exception:
                pass
        logger.info("Bank media closed call_id={}", call_id)
