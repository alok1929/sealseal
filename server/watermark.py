"""Pipecat processor: AudioSeal watermark on every outbound TTS audio frame."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from contextlib import AbstractContextManager
from typing import Any

import numpy as np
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

from audioseal_settings import AudioSealSettings
from diagnostics import (
    block_metrics,
    dump_session_wavs,
    idle_gap_before_session,
    log_block,
    log_session,
    next_utterance_session,
)
from detector import (
    detect_watermarked_block,
    embedded_message_bits,
    release_detection_slot,
    try_acquire_detection_slot,
)
from telemetry import telemetry_hub

_DUMP_WAV = os.environ.get("AUDIOSEAL_DUMP_WAV", "").strip().lower() in (
    "1",
    "true",
    "yes",
)

_FRAME_SAMPLES = 320

_VERBOSE_CHUNKS = os.environ.get("AUDIOSEAL_LOG_EACH_CHUNK", "").strip().lower() in (
    "1",
    "true",
    "yes",
)

_generator_lock = threading.Lock()
_stream_lock = threading.Lock()
_shared_generator: Any | None = None
_shared_model_card: str | None = None
_shared_device: str | None = None
_global_stream_ctx: AbstractContextManager[Any] | None = None
_global_stream_owner: str | None = None


def _ensure_torch_compile_disabled() -> None:
    os.environ.setdefault("NO_TORCH_COMPILE", "1")


def _clear_global_stream() -> None:
    global _global_stream_ctx, _global_stream_owner
    if _global_stream_ctx is not None:
        try:
            _global_stream_ctx.__exit__(None, None, None)
        except Exception as exc:
            logger.warning("AudioSeal stream exit error: {}", exc)
        finally:
            _global_stream_ctx = None
    _global_stream_owner = None


def _invalidate_shared_generator() -> None:
    global _shared_generator, _shared_model_card, _shared_device
    _clear_global_stream()
    _shared_generator = None
    _shared_model_card = None
    _shared_device = None


async def preload_audioseal_generator(settings: AudioSealSettings) -> None:
    """Warm shared weights off the asyncio event loop (startup / first call)."""
    if not settings.enabled:
        return
    try:
        await asyncio.to_thread(_load_shared_generator, settings.model_card, settings.device)
    except Exception as exc:
        logger.warning("AudioSeal preload failed: {}", exc)


def _load_shared_generator(model_card: str, device: str) -> Any:
    global _shared_generator, _shared_model_card, _shared_device
    with _generator_lock:
        if (
            _shared_generator is not None
            and _shared_model_card == model_card
            and _shared_device == device
        ):
            return _shared_generator
        _ensure_torch_compile_disabled()
        from audioseal import AudioSeal

        gen = AudioSeal.load_generator(model_card)
        gen = gen.to(device).eval()
        _shared_generator = gen
        _shared_model_card = model_card
        _shared_device = device
        logger.info(
            "AudioSeal generator loaded card={} device={} frame_size={}",
            model_card,
            device,
            getattr(gen, "frame_size", "?"),
        )
        return gen


def _acquire_global_stream(
    gen: Any,
    call_id: str | None,
    *,
    model_card: str,
    device: str,
) -> Any:
    """Single streaming session on the shared generator (one utterance at a time)."""
    global _global_stream_ctx, _global_stream_owner
    owner = call_id or "-"
    with _stream_lock:
        if _global_stream_owner == owner and _global_stream_ctx is not None:
            return gen
        if getattr(gen, "_streaming", False):
            logger.warning(
                "AudioSeal generator stuck streaming (owner={}); recovering",
                _global_stream_owner,
            )
            _clear_global_stream()
        if getattr(gen, "_streaming", False):
            logger.warning("AudioSeal generator still streaming; reloading weights")
            _invalidate_shared_generator()
            gen = _load_shared_generator(model_card, device)
        _global_stream_ctx = gen.streaming(batch_size=1)
        _global_stream_ctx.__enter__()
        _global_stream_owner = owner
        return gen


def _release_global_stream(call_id: str | None) -> None:
    owner = call_id or "-"
    with _stream_lock:
        if _global_stream_owner not in (None, owner):
            return
        _clear_global_stream()


def _pcm_bytes_to_float(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def _float_to_pcm_bytes(samples: np.ndarray) -> bytes:
    clipped = np.clip(samples, -1.0, 1.0)
    return (clipped * 32767.0).astype(np.int16).tobytes()


class AudioSealWatermarkProcessor(FrameProcessor):
    """Watermarks ``OutputAudioRawFrame`` between TTS and transport output."""

    def __init__(
        self,
        *,
        settings: AudioSealSettings | None = None,
        call_id: str | None = None,
        tts_provider: str = "deepgram",
    ) -> None:
        super().__init__(name="audioseal_watermark")
        self._settings = settings or AudioSealSettings.from_env()
        self._call_id = call_id
        self._tts_provider = tts_provider
        self._generator: Any | None = None
        self._pending = np.array([], dtype=np.float32)
        self._stream_open = False
        self._bot_speaking = False
        self._last_rate = 16000
        self._import_ok = True
        self._blocks_watermarked = 0
        self._samples_watermarked = 0
        self._last_watermarking_state: bool | None = None
        self._session_id = 0
        self._block_idx = 0
        self._session_n_blocks = 0
        self._chunk_arrival_mono = 0.0
        self._begin_wall_ms: float | None = None
        self._begin_duration_ms: float | None = None
        self._first_chunk_samples: int | None = None
        self._first_chunk_arrival_ms: float | None = None
        self._utterance_tracking = False
        self._session_had_seal = False
        self._wav_tts: list[np.ndarray] = []
        self._wav_out: list[np.ndarray] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        if self._settings.enabled:
            try:
                import torch  # noqa: F401
                from audioseal import AudioSeal  # noqa: F401
            except ImportError as exc:
                logger.warning("AudioSeal disabled (missing dependency): {}", exc)
                self._import_ok = False
            else:
                logger.info(
                    "AudioSeal processor ready call_id={} model={} device={} alpha={}",
                    call_id or "-",
                    self._settings.model_card,
                    self._settings.device,
                    self._settings.alpha,
                )
        elif not self._settings.enabled:
            logger.info("AudioSeal processor disabled (AUDIOSEAL_ENABLED=0)")

    @property
    def enabled(self) -> bool:
        return self._settings.enabled and self._import_ok

    def _watermarking_active(self) -> bool:
        if not self.enabled:
            return False
        return telemetry_hub.is_watermarking_enabled(self._call_id)

    def _telemetry_active(self) -> bool:
        return bool(self._call_id) and telemetry_hub.has_subscribers(self._call_id)

    def _diagnostics_active(self) -> bool:
        return bool(self._call_id)

    def _queue_ms_since_chunk(self) -> float:
        if self._chunk_arrival_mono <= 0:
            return 0.0
        return (time.monotonic() - self._chunk_arrival_mono) * 1000.0

    def _on_chunk_arrival(self, samples: np.ndarray) -> None:
        self._chunk_arrival_mono = time.monotonic()
        if self._utterance_tracking and self._first_chunk_samples is None:
            self._first_chunk_samples = int(samples.size)
            from diagnostics import call_t_ms

            self._first_chunk_arrival_ms = call_t_ms(self._call_id)

    def _on_bot_utterance_start(self) -> None:
        self._utterance_tracking = True
        self._block_idx = 0
        self._session_n_blocks = 0
        self._begin_wall_ms = None
        self._begin_duration_ms = None
        self._first_chunk_samples = None
        self._first_chunk_arrival_ms = None
        self._wav_tts = []
        self._wav_out = []
        self._session_had_seal = False
        if not self._watermarking_active() and self._call_id:
            self._session_id = next_utterance_session(self._call_id)

    def _finish_session(self, end_reason: str) -> None:
        if not self._call_id or not self._utterance_tracking:
            return
        if self._session_id <= 0 and self._session_n_blocks <= 0:
            self._utterance_tracking = False
            return
        log_session(
            self._call_id,
            session_id=self._session_id,
            seal_on=self._session_had_seal,
            begin_wall_ms=self._begin_wall_ms,
            begin_duration_ms=self._begin_duration_ms,
            end_reason=end_reason,
            tts_provider=self._tts_provider,
            idle_gap_s=idle_gap_before_session(self._call_id),
            first_chunk_samples=self._first_chunk_samples,
            first_chunk_arrival_ms=self._first_chunk_arrival_ms,
            n_blocks=self._session_n_blocks,
        )
        if _DUMP_WAV and self._session_id > 0 and (self._wav_tts or self._wav_out):
            tts = (
                np.concatenate(self._wav_tts)
                if self._wav_tts
                else np.array([], dtype=np.float32)
            )
            out = (
                np.concatenate(self._wav_out)
                if self._wav_out
                else np.array([], dtype=np.float32)
            )
            dump_session_wavs(
                self._call_id,
                self._session_id,
                tts,
                out,
                self._last_rate,
            )
        self._utterance_tracking = False
        self._session_id = 0
        self._session_n_blocks = 0

    def _record_block_diagnostics(
        self,
        *,
        block: np.ndarray,
        out: np.ndarray,
        raw_residual: np.ndarray,
        scaled_residual: np.ndarray,
        seal_on: bool,
        compute_ms: float,
        pending_samples: int,
        sample_rate: int,
    ) -> None:
        if not self._diagnostics_active():
            return
        if self._session_id <= 0 and seal_on:
            return
        block_idx = self._block_idx
        self._block_idx += 1
        self._session_n_blocks += 1
        speech_rms, speech_peak = block_metrics(block)
        if seal_on:
            res_rms, res_peak = block_metrics(raw_residual)
        else:
            res_rms, res_peak = 0.0, 0.0
        out_peak = float(np.max(np.abs(out))) if out.size else 0.0
        log_block(
            self._call_id or "",
            session_id=self._session_id,
            block_idx=block_idx,
            seal_on=seal_on,
            speech_rms=speech_rms,
            speech_peak=speech_peak,
            residual_rms=res_rms,
            residual_peak=res_peak,
            out_peak=out_peak,
            compute_ms=compute_ms,
            queue_ms=self._queue_ms_since_chunk(),
            pending_samples=pending_samples,
        )
        if _DUMP_WAV and self._session_id > 0:
            self._wav_tts.append(block.copy())
            self._wav_out.append(out.copy())
        self._schedule_telemetry(
            sample_rate=sample_rate,
            watermarking_enabled=seal_on,
            original=block,
            residual=scaled_residual,
            output=out,
            watermark_ms=compute_ms,
            pending_samples=pending_samples,
            raw_residual=raw_residual if seal_on else None,
            compute_ms=compute_ms,
        )
        self._schedule_detector(
            audio=out,
            sample_rate=sample_rate,
            session_id=self._session_id,
            block_idx=block_idx,
            seal_on=seal_on,
        )

    def _schedule_detector(
        self,
        *,
        audio: np.ndarray,
        sample_rate: int,
        session_id: int,
        block_idx: int,
        seal_on: bool,
    ) -> None:
        if not self._telemetry_active() or not self._call_id:
            return
        if audio.size == 0:
            return
        if not try_acquire_detection_slot():
            return
        call_id = self._call_id
        settings = self._settings
        generator = self._generator if seal_on else None
        chunk = audio.astype(np.float32, copy=True)

        async def _run() -> None:
            try:
                prob, bits, detect_ms = await asyncio.to_thread(
                    detect_watermarked_block,
                    chunk,
                    sample_rate=sample_rate,
                    model_card=settings.detector_model_card,
                    device=settings.device,
                )
            except Exception as exc:
                logger.warning(
                    "AudioSeal detection failed call_id={} block={}: {}",
                    call_id,
                    block_idx,
                    exc,
                )
                return
            finally:
                release_detection_slot()

            embedded = embedded_message_bits(generator) if seal_on else None
            await telemetry_hub.publish_detection(
                call_id=call_id,
                session_id=session_id,
                block_idx=block_idx,
                sample_rate=sample_rate,
                watermarking_enabled=seal_on,
                detect_prob=prob,
                message_bits=bits,
                embedded_bits=embedded,
                detect_ms=detect_ms,
            )

        self._submit_coro(_run())

    def _log_measurement_chunks_passthrough(
        self,
        samples: np.ndarray,
        sample_rate: int,
    ) -> None:
        if not self._diagnostics_active() or samples.size == 0:
            return
        if self._session_id <= 0:
            return
        zeros = np.zeros(_FRAME_SAMPLES, dtype=np.float32)
        idx = 0
        while idx < samples.size:
            end = min(idx + _FRAME_SAMPLES, samples.size)
            piece = samples[idx:end]
            block = (
                piece
                if piece.size == _FRAME_SAMPLES
                else np.pad(piece, (0, _FRAME_SAMPLES - piece.size))
            )
            idx += _FRAME_SAMPLES
            self._record_block_diagnostics(
                block=block,
                out=block,
                raw_residual=zeros,
                scaled_residual=zeros,
                seal_on=False,
                compute_ms=0.0,
                pending_samples=0,
                sample_rate=sample_rate,
            )

    def _get_generator(self) -> Any:
        if self._generator is None:
            self._generator = _load_shared_generator(
                self._settings.model_card, self._settings.device
            )
        return self._generator

    def _begin_stream_sync(self) -> None:
        if not self._watermarking_active() or self._stream_open:
            return
        t0 = time.perf_counter()
        wall_start = time.time() * 1000.0
        gen = self._get_generator()
        self._generator = _acquire_global_stream(
            gen,
            self._call_id,
            model_card=self._settings.model_card,
            device=self._settings.device,
        )
        self._stream_open = True
        self._blocks_watermarked = 0
        self._samples_watermarked = 0
        self._session_id += 1
        self._block_idx = 0
        self._session_had_seal = True
        self._begin_wall_ms = wall_start
        self._begin_duration_ms = (time.perf_counter() - t0) * 1000.0
        logger.info(
            "AudioSeal streaming utterance started call_id={} model={} device={}",
            self._call_id or "-",
            self._settings.model_card,
            self._settings.device,
        )
        if self._call_id:
            asyncio.create_task(
                telemetry_hub.publish_stream_begin(
                    call_id=self._call_id,
                    session_id=self._session_id,
                )
            )

    def _schedule_telemetry(
        self,
        *,
        sample_rate: int,
        watermarking_enabled: bool,
        original: np.ndarray,
        residual: np.ndarray,
        output: np.ndarray,
        watermark_ms: float,
        pending_samples: int,
        raw_residual: np.ndarray | None,
        compute_ms: float,
    ) -> None:
        if not self._telemetry_active() or not self._call_id:
            return

        session_id = self._session_id
        block_idx = max(0, self._block_idx - 1)

        async def _send() -> None:
            await telemetry_hub.publish_block(
                call_id=self._call_id,
                sample_rate=sample_rate,
                watermarking_enabled=watermarking_enabled,
                original=original,
                residual=residual,
                output=output,
                watermark_ms=watermark_ms,
                pending_samples=pending_samples,
                bot_speaking=self._bot_speaking,
                session_id=session_id,
                block_idx=block_idx,
                compute_ms=compute_ms,
                raw_residual=raw_residual,
            )

        self._submit_coro(_send())

    def _submit_coro(self, coro: Any) -> None:
        """Schedule ``coro`` on the server loop.

        Diagnostics for the passthrough path run in ``asyncio.to_thread``, which
        has no running loop, so ``asyncio.create_task`` cannot be used there.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = self._loop
            if loop is None or loop.is_closed():
                coro.close()
                return
            try:
                loop.call_soon_threadsafe(loop.create_task, coro)
            except RuntimeError:
                coro.close()
            return
        self._loop = loop
        loop.create_task(coro)

    def _end_stream(self, *, end_reason: str | None = None) -> None:
        if self._stream_open:
            logger.info(
                "AudioSeal streaming utterance ended call_id={} blocks={} samples={} rate={}Hz",
                self._call_id or "-",
                self._blocks_watermarked,
                self._samples_watermarked,
                self._last_rate,
            )
        if self._stream_open:
            _release_global_stream(self._call_id)
        was_open = self._stream_open
        self._stream_open = False
        self._pending = np.array([], dtype=np.float32)
        if was_open and end_reason:
            self._finish_session(end_reason)

    def _compute_watermark(
        self, block: np.ndarray, sample_rate: int
    ) -> tuple[np.ndarray, np.ndarray, float, np.ndarray]:
        import torch

        device = self._settings.device
        use_cuda = device.startswith("cuda") and torch.cuda.is_available()
        if use_cuda:
            torch.cuda.synchronize()
        t0 = time.perf_counter()
        gen = self._get_generator()
        wav = torch.from_numpy(block).float().unsqueeze(0).unsqueeze(0)
        wav = wav.to(device)
        with torch.inference_mode():
            wm = gen.get_watermark(wav, sample_rate=sample_rate)
            raw = wm.squeeze().cpu().numpy()
            residual = (self._settings.alpha * raw).astype(np.float32, copy=False)
            out = block + residual
        if use_cuda:
            torch.cuda.synchronize()
        wm_ms = (time.perf_counter() - t0) * 1000.0
        return out, residual, wm_ms, raw.astype(np.float32, copy=False)

    async def _process_block(self, block: np.ndarray, sample_rate: int) -> np.ndarray:
        active = self._watermarking_active()

        out: np.ndarray
        residual: np.ndarray
        wm_ms: float
        raw = np.zeros_like(block)

        if active:
            if not self._stream_open:
                self._begin_stream_sync()
            try:
                out, residual, wm_ms, raw = await asyncio.to_thread(
                    self._compute_watermark, block, sample_rate
                )
            except Exception as exc:
                logger.warning(
                    "AudioSeal block failed call_id={}: {}",
                    self._call_id or "-",
                    exc,
                )
                self._end_stream(end_reason="cancel")
                out = block
                residual = np.zeros_like(block)
                raw = np.zeros_like(block)
                wm_ms = 0.0
            else:
                self._blocks_watermarked += 1
                self._samples_watermarked += _FRAME_SAMPLES
                if _VERBOSE_CHUNKS:
                    logger.debug(
                        "AudioSeal watermarked block call_id={} block#={} rate={}Hz",
                        self._call_id or "-",
                        self._blocks_watermarked,
                        sample_rate,
                    )
        else:
            out = block
            residual = np.zeros_like(block)
            wm_ms = 0.0

        self._record_block_diagnostics(
            block=block,
            out=out,
            raw_residual=raw,
            scaled_residual=residual,
            seal_on=active,
            compute_ms=wm_ms,
            pending_samples=int(self._pending.size),
            sample_rate=sample_rate,
        )
        return out

    async def _drain_pending_blocks(self) -> np.ndarray:
        out: list[np.ndarray] = []
        while self._pending.size >= _FRAME_SAMPLES:
            block = self._pending[:_FRAME_SAMPLES]
            self._pending = self._pending[_FRAME_SAMPLES:]
            out.append(await self._process_block(block, self._last_rate))
        if not out:
            return np.array([], dtype=np.float32)
        return np.concatenate(out)

    async def _flush_tail(self) -> np.ndarray:
        if self._pending.size == 0:
            return np.array([], dtype=np.float32)
        pad = (-self._pending.size) % _FRAME_SAMPLES
        padded = np.pad(self._pending, (0, pad)) if pad else self._pending.copy()
        self._pending = np.array([], dtype=np.float32)
        processed = await self._process_block(padded, self._last_rate)
        return processed[: padded.size - pad]

    async def _ingest_output_audio(self, frame: OutputAudioRawFrame) -> OutputAudioRawFrame | None:
        if not self._watermarking_active():
            return frame

        samples = _pcm_bytes_to_float(frame.audio)
        if samples.size == 0:
            return None
        self._on_chunk_arrival(samples)
        self._last_rate = int(frame.sample_rate or 0) or self._last_rate
        self._pending = np.concatenate((self._pending, samples))
        watermarked = await self._drain_pending_blocks()
        if watermarked.size == 0:
            return None
        return OutputAudioRawFrame(
            audio=_float_to_pcm_bytes(watermarked),
            sample_rate=frame.sample_rate,
            num_channels=frame.num_channels,
        )

    async def _flush_pending_audio(
        self, direction: FrameDirection, *, end_reason: str = "bot_stopped"
    ) -> None:
        if self._pending.size > 0 or self._stream_open:
            tail = await self._flush_tail()
            if tail.size > 0:
                await self.push_frame(
                    OutputAudioRawFrame(
                        audio=_float_to_pcm_bytes(tail),
                        sample_rate=self._last_rate,
                        num_channels=1,
                    ),
                    direction,
                )
        had_stream = self._stream_open
        self._end_stream(end_reason=end_reason if had_stream else None)
        if not had_stream and self._utterance_tracking:
            self._finish_session(end_reason)

    async def _sync_watermark_toggle(self, direction: FrameDirection) -> None:
        """Flush buffered TTS when runtime toggle turns watermarking off mid-utterance."""
        active = self._watermarking_active()
        if self._last_watermarking_state is None:
            self._last_watermarking_state = active
            return
        if active != self._last_watermarking_state:
            if not active and (self._pending.size > 0 or self._stream_open):
                await self._flush_pending_audio(direction, end_reason="toggle")
            elif not active:
                self._end_stream(end_reason="toggle")
            self._last_watermarking_state = active

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        self._loop = asyncio.get_running_loop()
        await super().process_frame(frame, direction)

        if not self.enabled and not self._telemetry_active() and not self._diagnostics_active():
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, BotStartedSpeakingFrame):
            self._bot_speaking = True
            self._on_bot_utterance_start()
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, BotStoppedSpeakingFrame):
            self._bot_speaking = False
            await self._flush_pending_audio(direction, end_reason="bot_stopped")
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, (EndFrame, CancelFrame)):
            self._bot_speaking = False
            reason = "cancel" if isinstance(frame, CancelFrame) else "end"
            await self._flush_pending_audio(direction, end_reason=reason)
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, OutputAudioRawFrame):
            await self._sync_watermark_toggle(direction)
            if not self._watermarking_active():
                samples = _pcm_bytes_to_float(frame.audio)
                if samples.size > 0:
                    rate = int(frame.sample_rate or 0) or self._last_rate
                    self._last_rate = rate
                    self._on_chunk_arrival(samples)
                await self.push_frame(frame, direction)
                if samples.size > 0 and self._diagnostics_active():
                    rate = int(frame.sample_rate or 0) or self._last_rate
                    snap = samples.copy()
                    asyncio.create_task(
                        asyncio.to_thread(
                            self._log_measurement_chunks_passthrough, snap, rate
                        )
                    )
                return

            watermarked = await self._ingest_output_audio(frame)
            if watermarked is not None:
                await self.push_frame(watermarked, direction)
            return

        await self.push_frame(frame, direction)