"""AudioSeal telemetry WebSocket, toggle, notes, and log download."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import Response
from loguru import logger
from pydantic import BaseModel, Field

from diagnostics import build_call_logs_zip, log_note
from telemetry import telemetry_hub

router = APIRouter()


class AudioSealToggleRequest(BaseModel):
    call_id: str = Field(min_length=1)
    enabled: bool


class AudioSealToggleResponse(BaseModel):
    call_id: str
    enabled: bool


class AudioSealNoteRequest(BaseModel):
    call_id: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=2000)


class AudioSealNoteResponse(BaseModel):
    call_id: str
    text: str
    t_ms: float


@router.post("/audioseal/toggle")
async def audioseal_toggle(body: AudioSealToggleRequest) -> AudioSealToggleResponse:
    call_id = body.call_id.strip()
    telemetry_hub.set_watermarking_enabled(call_id, body.enabled)
    await telemetry_hub.publish_toggle(call_id, body.enabled)
    logger.info("AudioSeal toggle call_id={} enabled={}", call_id, body.enabled)
    return AudioSealToggleResponse(call_id=call_id, enabled=body.enabled)


@router.post("/audioseal/note")
async def audioseal_note(body: AudioSealNoteRequest) -> AudioSealNoteResponse:
    call_id = body.call_id.strip()
    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="text required")
    t_ms = log_note(call_id, text=text)
    return AudioSealNoteResponse(call_id=call_id, text=text, t_ms=t_ms)


@router.get("/audioseal/logs/{call_id}.zip")
async def audioseal_logs_zip(call_id: str) -> Response:
    call_id = call_id.strip()
    if not call_id:
        raise HTTPException(status_code=400, detail="call_id required")
    payload = build_call_logs_zip(call_id)
    return Response(
        content=payload,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{call_id}-audioseal-logs.zip"'},
    )


@router.websocket("/audioseal/telemetry")
async def audioseal_telemetry_ws(websocket: WebSocket) -> None:
    call_id = (websocket.query_params.get("call_id") or "").strip()
    if not call_id:
        await websocket.close(code=1008, reason="call_id query parameter required")
        return
    await websocket.accept()
    telemetry_hub.set_watermarking_enabled(call_id, False)
    logger.info("AudioSeal telemetry subscribed call_id={} default=off", call_id)
    try:
        async for message in telemetry_hub.subscribe(call_id):
            await websocket.send_text(message)
    except WebSocketDisconnect:
        logger.info("AudioSeal telemetry disconnected call_id={}", call_id)