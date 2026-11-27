"""Shared AudioSeal detector for post-hoc verification on watermarked TTS blocks."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import numpy as np
from loguru import logger

from audioseal_settings import AudioSealSettings

_detector_lock = threading.Lock()
# Cap concurrent detector runs so inference does not contend with TTS / watermark threads.
_detection_slots = threading.BoundedSemaphore(2)
_shared_detector: Any | None = None
_shared_detector_card: str | None = None
_shared_detector_device: str | None = None


def _load_shared_detector(model_card: str, device: str) -> Any:
    global _shared_detector, _shared_detector_card, _shared_detector_device
    with _detector_lock:
        if (
            _shared_detector is not None
            and _shared_detector_card == model_card
            and _shared_detector_device == device
        ):
            return _shared_detector
        from audioseal import AudioSeal

        det = AudioSeal.load_detector(model_card)
        det = det.to(device).eval()
        _shared_detector = det
        _shared_detector_card = model_card
        _shared_detector_device = device
        logger.info("AudioSeal detector loaded card={} device={}", model_card, device)
        return det


def try_acquire_detection_slot() -> bool:
    return _detection_slots.acquire(blocking=False)


def release_detection_slot() -> None:
    _detection_slots.release()


async def preload_audioseal_detector(settings: AudioSealSettings) -> None:
    try:
        await asyncio.to_thread(
            _load_shared_detector, settings.detector_model_card, settings.device
        )
    except Exception as exc:
        logger.warning("AudioSeal detector preload failed: {}", exc)


def embedded_message_bits(generator: Any | None) -> list[int] | None:
    if generator is None:
        return None
    msg = getattr(generator, "message", None)
    if msg is None or getattr(msg, "numel", lambda: 0)() == 0:
        return None
    try:
        import torch

        if not isinstance(msg, torch.Tensor):
            return None
        return [int(x) for x in msg.reshape(-1).detach().cpu().tolist()]
    except Exception:
        return None


def detect_watermarked_block(
    samples: np.ndarray,
    *,
    sample_rate: int,
    model_card: str,
    device: str,
) -> tuple[float, list[int], float]:
    """Run detector on one block; returns (probability, message_bits, compute_ms)."""
    import torch

    det = _load_shared_detector(model_card, device)
    use_cuda = device.startswith("cuda") and torch.cuda.is_available()
    if use_cuda:
        torch.cuda.synchronize()
    t0 = time.perf_counter()
    wav = torch.from_numpy(samples.astype(np.float32, copy=False)).unsqueeze(0).unsqueeze(0)
    wav = wav.to(device)
    with torch.inference_mode():
        prob, msg = det.detect_watermark(wav, sample_rate=sample_rate)
    if use_cuda:
        torch.cuda.synchronize()
    detect_ms = (time.perf_counter() - t0) * 1000.0
    detect_prob = float(prob.reshape(-1)[0].item())
    bits = [int(x) for x in msg.reshape(-1).detach().cpu().tolist()]
    return detect_prob, bits, detect_ms