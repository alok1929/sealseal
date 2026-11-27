"""Live AudioSeal telemetry and per-call watermark toggles."""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import AsyncIterator
from typing import Any

import numpy as np

from audioseal_settings import AudioSealSettings
from diagnostics import call_t_ms

_SILENCE_RMS = 1e-5


def _rms(block: np.ndarray) -> float:
    if block.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(block.astype(np.float64)))))


def residual_to_speech_db(
    speech: np.ndarray,
    residual: np.ndarray,
    *,
    seal_on: bool,
) -> float | None:
    if not seal_on:
        return None
    speech_rms = _rms(speech)
    if speech_rms < _SILENCE_RMS:
        return None
    residual_rms = _rms(residual)
    if residual_rms <= 0.0:
        return None
    return 20.0 * math.log10(residual_rms / speech_rms)


class AudioSealTelemetryHub:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._queues: dict[str, set[asyncio.Queue[str]]] = {}
        self._runtime_enabled: dict[str, bool] = {}
        self._latencies: dict[str, list[float]] = {}

    def default_watermark_enabled(self) -> bool:
        return AudioSealSettings.from_env().enabled

    def is_watermarking_enabled(self, call_id: str | None) -> bool:
        if not call_id:
            return self.default_watermark_enabled()
        if call_id in self._runtime_enabled:
            return self._runtime_enabled[call_id]
        return self.default_watermark_enabled()

    def set_watermarking_enabled(self, call_id: str, enabled: bool) -> None:
        self._runtime_enabled[call_id] = enabled

    def has_subscribers(self, call_id: str | None) -> bool:
        if not call_id:
            return False
        return bool(self._queues.get(call_id))

    def latency_stats(self, call_id: str) -> dict[str, float]:
        samples = self._latencies.get(call_id) or []
        if not samples:
            return {"last_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0}
        ordered = sorted(samples)
        n = len(ordered)
        p50 = ordered[n // 2]
        p95 = ordered[int(n * 0.95)] if n > 1 else ordered[-1]
        return {"last_ms": samples[-1], "p50_ms": p50, "p95_ms": p95}

    def _record_latency(self, call_id: str, ms: float) -> None:
        if ms <= 0:
            return
        bucket = self._latencies.setdefault(call_id, [])
        bucket.append(ms)
        if len(bucket) > 200:
            del bucket[:-200]

    async def subscribe(self, call_id: str) -> AsyncIterator[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=128)
        async with self._lock:
            self._queues.setdefault(call_id, set()).add(queue)
        try:
            hello = {
                "type": "hello",
                "call_id": call_id,
                "watermarking_enabled": self.is_watermarking_enabled(call_id),
                "ts": time.time(),
            }
            yield json.dumps(hello)
            while True:
                yield await queue.get()
        finally:
            async with self._lock:
                subs = self._queues.get(call_id)
                if subs is not None:
                    subs.discard(queue)
                    if not subs:
                        self._queues.pop(call_id, None)
                        self._latencies.pop(call_id, None)

    async def publish_stream_begin(
        self,
        *,
        call_id: str | None,
        session_id: int,
    ) -> None:
        if not call_id or not self.has_subscribers(call_id):
            return
        payload = json.dumps(
            {
                "type": "stream_begin",
                "call_id": call_id,
                "session_id": session_id,
                "t_ms": round(call_t_ms(call_id), 3),
                "ts": time.time(),
            }
        )
        async with self._lock:
            for queue in list(self._queues.get(call_id, ())):
                try:
                    queue.put_nowait(payload)
                except asyncio.QueueFull:
                    pass

    async def publish_block(
        self,
        *,
        call_id: str | None,
        sample_rate: int,
        watermarking_enabled: bool,
        original: np.ndarray,
        residual: np.ndarray,
        output: np.ndarray,
        watermark_ms: float,
        pending_samples: int,
        bot_speaking: bool,
        session_id: int,
        block_idx: int,
        compute_ms: float,
        raw_residual: np.ndarray | None = None,
    ) -> None:
        if not call_id or not self.has_subscribers(call_id):
            return
        self._record_latency(call_id, compute_ms if watermarking_enabled else 0.0)
        stats = self.latency_stats(call_id)
        resid = raw_residual if raw_residual is not None else residual
        ratio_db = residual_to_speech_db(
            original, resid, seal_on=watermarking_enabled
        )
        amp_tts = float(np.max(np.abs(original))) if original.size else 0.0
        amp_residual = float(np.max(np.abs(resid))) if resid.size else 0.0
        amp_out = float(np.max(np.abs(output))) if output.size else 0.0
        payload: dict[str, Any] = {
            "type": "block",
            "call_id": call_id,
            "ts": time.time(),
            "sample_rate": sample_rate,
            "watermarking_enabled": watermarking_enabled,
            "watermark_ms": round(watermark_ms, 3),
            "compute_ms": round(compute_ms, 3),
            "pending_samples": pending_samples,
            "bot_speaking": bot_speaking,
            "latency": stats,
            "session_id": session_id,
            "block_idx": block_idx,
            "ratio_db": round(ratio_db, 3) if ratio_db is not None else None,
            "amp_tts": amp_tts,
            "amp_residual": amp_residual,
            "amp_out": amp_out,
        }
        text = json.dumps(payload)
        async with self._lock:
            for queue in list(self._queues.get(call_id, ())):
                try:
                    queue.put_nowait(text)
                except asyncio.QueueFull:
                    pass

    async def publish_detection(
        self,
        *,
        call_id: str | None,
        session_id: int,
        block_idx: int,
        sample_rate: int,
        watermarking_enabled: bool,
        detect_prob: float,
        message_bits: list[int],
        embedded_bits: list[int] | None,
        detect_ms: float,
    ) -> None:
        if not call_id or not self.has_subscribers(call_id):
            return
        match = None
        if watermarking_enabled and embedded_bits is not None and message_bits:
            match = embedded_bits == message_bits
        payload = json.dumps(
            {
                "type": "detection",
                "call_id": call_id,
                "session_id": session_id,
                "block_idx": block_idx,
                "sample_rate": sample_rate,
                "watermarking_enabled": watermarking_enabled,
                "detect_prob": round(detect_prob, 4),
                "message_bits": message_bits,
                "embedded_bits": embedded_bits,
                "message_match": match,
                "detect_ms": round(detect_ms, 3),
                "t_ms": round(call_t_ms(call_id), 3),
                "ts": time.time(),
            }
        )
        async with self._lock:
            for queue in list(self._queues.get(call_id, ())):
                try:
                    queue.put_nowait(payload)
                except asyncio.QueueFull:
                    pass

    async def publish_toggle(self, call_id: str, enabled: bool) -> None:
        payload = json.dumps(
            {
                "type": "toggle",
                "call_id": call_id,
                "watermarking_enabled": enabled,
                "ts": time.time(),
            }
        )
        async with self._lock:
            for queue in list(self._queues.get(call_id, ())):
                try:
                    queue.put_nowait(payload)
                except asyncio.QueueFull:
                    pass


telemetry_hub = AudioSealTelemetryHub()