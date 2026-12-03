"""AudioSeal writer: one temporary identity T stamped on every outbound block."""

from __future__ import annotations

import os
import threading
import time
from typing import Any

import numpy as np
from loguru import logger

from settings import AUDIOSEAL_ALPHA, AUDIOSEAL_DEVICE, AUDIOSEAL_MODEL

# AudioSeal's 16-bit generator needs ~100 ms+ per embed for reliable payload recovery.
# 20 ms (320) blocks do not carry a readable identity.
_FRAME_SAMPLES = 1600
_generator_lock = threading.Lock()
_shared_generator: Any | None = None
_shared_model_card: str | None = None
_shared_device: str | None = None


def _ensure_torch_compile_disabled() -> None:
    os.environ.setdefault("NO_TORCH_COMPILE", "1")


def generator_status() -> dict[str, Any]:
    return {
        "role": "encoder",
        "loaded": _shared_generator is not None,
        "model": _shared_model_card,
        "device": _shared_device,
        "frame_size": getattr(_shared_generator, "frame_size", None)
        if _shared_generator is not None
        else None,
    }


def load_generator(model_card: str = AUDIOSEAL_MODEL, device: str = AUDIOSEAL_DEVICE) -> Any:
    global _shared_generator, _shared_model_card, _shared_device
    with _generator_lock:
        if (
            _shared_generator is not None
            and _shared_model_card == model_card
            and _shared_device == device
        ):
            logger.info(
                "AudioSeal ENCODER already loaded model={} device={}",
                model_card,
                device,
            )
            return _shared_generator
        _ensure_torch_compile_disabled()
        from audioseal import AudioSeal

        logger.info(
            "AudioSeal ENCODER loading model={} device={} …",
            model_card,
            device,
        )
        gen = AudioSeal.load_generator(model_card)
        gen = gen.to(device).eval()
        _shared_generator = gen
        _shared_model_card = model_card
        _shared_device = device
        logger.info(
            "AudioSeal ENCODER model loaded model={} device={} frame_size={}",
            model_card,
            device,
            getattr(gen, "frame_size", "?"),
        )
        return gen


def pcm_bytes_to_float(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def float_to_pcm_bytes(samples: np.ndarray) -> bytes:
    clipped = np.clip(samples, -1.0, 1.0)
    return (clipped * 32767.0).astype(np.int16).tobytes()


class CallWatermarker:
    """Buffers 20 ms frames and embeds the same message T for the whole call.

    Uses the 16-bit AudioSeal generator (not the streaming card). The streaming
    public checkpoint does not recover a fixed payload with audioseal_detector_16bits.
    """

    def __init__(
        self,
        bits: list[int],
        *,
        sample_rate: int = 16000,
        alpha: float = AUDIOSEAL_ALPHA,
        device: str = AUDIOSEAL_DEVICE,
        model_card: str = AUDIOSEAL_MODEL,
    ) -> None:
        import torch

        self._bits = [int(b) for b in bits]
        self._message = torch.tensor([self._bits], dtype=torch.long)
        self._sample_rate = sample_rate
        self._alpha = alpha
        self._device = device
        self._model_card = model_card
        self._pending = np.array([], dtype=np.float32)
        self._gen: Any | None = None
        self._blocks = 0
        # Ensure encoder weights are resident before the first block.
        self._get_generator()
        logger.info(
            "Writer ready bits={} rate={}Hz encoder_model={} encoder_status={}",
            "".join(str(b) for b in self._bits),
            self._sample_rate,
            self._model_card,
            generator_status(),
        )

    def _get_generator(self) -> Any:
        if self._gen is None:
            self._gen = load_generator(self._model_card, self._device)
        return self._gen

    def _watermark_block(self, block: np.ndarray) -> np.ndarray:
        import torch

        gen = self._get_generator()
        device = self._device
        use_cuda = device.startswith("cuda") and torch.cuda.is_available()
        if use_cuda:
            torch.cuda.synchronize()
        t0 = time.perf_counter()
        wav = torch.from_numpy(block).float().unsqueeze(0).unsqueeze(0).to(device)
        message = self._message.to(device=device)
        with torch.inference_mode():
            wm = gen.get_watermark(wav, sample_rate=self._sample_rate, message=message)
            residual = (self._alpha * wm.squeeze().cpu().numpy()).astype(np.float32)
            out = block + residual
        if use_cuda:
            torch.cuda.synchronize()
        _ = (time.perf_counter() - t0) * 1000.0
        self._blocks += 1
        return out

    def ingest(self, pcm: bytes) -> bytes:
        if not pcm:
            return b""
        samples = pcm_bytes_to_float(pcm)
        self._pending = np.concatenate((self._pending, samples))
        out_parts: list[np.ndarray] = []
        while self._pending.size >= _FRAME_SAMPLES:
            block = self._pending[:_FRAME_SAMPLES]
            self._pending = self._pending[_FRAME_SAMPLES:]
            out_parts.append(self._watermark_block(block))
        if not out_parts:
            return b""
        return float_to_pcm_bytes(np.concatenate(out_parts))

    def flush(self) -> bytes:
        if self._pending.size == 0:
            return b""
        pad = (-self._pending.size) % _FRAME_SAMPLES
        padded = np.pad(self._pending, (0, pad)) if pad else self._pending.copy()
        original = self._pending.size
        self._pending = np.array([], dtype=np.float32)
        out = self._watermark_block(padded)
        return float_to_pcm_bytes(out[:original])

    def close(self) -> bytes:
        return self.flush()
