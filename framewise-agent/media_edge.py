"""Ship TTS audio to the bank writer; play TTS locally so the caller always hears the bot.

Detection still runs on the bank → telephony path. Returned post-codec audio is
consumed (and logged) but not used for playback, so a stalled return path cannot
silence the agent.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import websockets
from loguru import logger
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    CancelFrame,
    EndFrame,
    Frame,
    OutputAudioRawFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from config import BANK_MEDIA_URL, SAMPLE_RATE


class BankMediaEdgeProcessor(FrameProcessor):
    """Pipecat edge: passthrough TTS to the transport, fork a copy to bank-server."""

    def __init__(self, *, call_id: str, sample_rate: int = SAMPLE_RATE) -> None:
        super().__init__(name="bank_media_edge")
        self._call_id = call_id
        self._sample_rate = sample_rate
        self._ws: Any | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._send_lock = asyncio.Lock()
        self._open = False
        self._returned_bytes = 0

    async def _ensure_open(self) -> None:
        if self._open and self._ws is not None:
            return
        url = f"{BANK_MEDIA_URL}/{self._call_id}?sample_rate={self._sample_rate}"
        logger.info("Bank media connecting call_id={} url={}", self._call_id, url)
        self._ws = await websockets.connect(url, max_size=8 * 1024 * 1024)
        self._open = True
        self._reader_task = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        """Drain post-codec audio so the bank socket stays healthy; do not play it."""
        assert self._ws is not None
        try:
            async for message in self._ws:
                if isinstance(message, bytes):
                    self._returned_bytes += len(message)
                    if self._returned_bytes == len(message):
                        logger.info(
                            "Bank media first return call_id={} bytes={}",
                            self._call_id,
                            len(message),
                        )
                elif isinstance(message, str):
                    try:
                        payload = json.loads(message)
                    except json.JSONDecodeError:
                        continue
                    if payload.get("type") == "error":
                        logger.warning(
                            "Bank media error call_id={}: {}",
                            self._call_id,
                            payload.get("detail"),
                        )
        except websockets.ConnectionClosed:
            logger.info(
                "Bank media closed call_id={} returned_bytes={}",
                self._call_id,
                self._returned_bytes,
            )
        except Exception as exc:
            logger.exception("Bank media reader failed call_id={}: {}", self._call_id, exc)
        finally:
            self._open = False

    async def _send_bytes(self, data: bytes) -> None:
        await self._ensure_open()
        assert self._ws is not None
        async with self._send_lock:
            await self._ws.send(data)

    async def _send_json(self, payload: dict[str, Any]) -> None:
        await self._ensure_open()
        assert self._ws is not None
        async with self._send_lock:
            await self._ws.send(json.dumps(payload))

    async def _fork_to_bank(self, data: bytes) -> None:
        try:
            await self._send_bytes(data)
        except Exception as exc:
            logger.warning("Bank media send failed call_id={}: {}", self._call_id, exc)

    async def _close(self) -> None:
        if self._ws is None:
            return
        try:
            await self._send_json({"type": "end"})
        except Exception:
            pass
        if self._reader_task is not None:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except asyncio.CancelledError:
                pass
            self._reader_task = None
        try:
            await self._ws.close()
        except Exception:
            pass
        self._ws = None
        self._open = False
        logger.info(
            "Bank media edge closed call_id={} returned_bytes={}",
            self._call_id,
            self._returned_bytes,
        )

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if isinstance(frame, BotStartedSpeakingFrame):
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, BotStoppedSpeakingFrame):
            try:
                await self._send_json({"type": "flush"})
            except Exception as exc:
                logger.warning("Bank media flush failed call_id={}: {}", self._call_id, exc)
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, (EndFrame, CancelFrame)):
            await self._close()
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, OutputAudioRawFrame):
            # Playback first — never block the caller on the bank round-trip.
            await self.push_frame(frame, direction)
            if frame.audio:
                # Fork a copy to the bank writer / telephony detector.
                asyncio.create_task(self._fork_to_bank(frame.audio))
            return

        await self.push_frame(frame, direction)
