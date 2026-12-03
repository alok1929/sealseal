"""AudioSeal detector for one-second post-codec windows."""

from __future__ import annotations

import threading
import time
from typing import Any

import numpy as np
from loguru import logger

from settings import AUDIOSEAL_DETECTOR_MODEL, AUDIOSEAL_DEVICE

_lock = threading.Lock()
_shared: Any | None = None
_shared_card: str | None = None
_shared_device: str | None = None


def detector_status() -> dict[str, Any]:
    return {
        "role": "decoder",
        "loaded": _shared is not None,
        "model": _shared_card,
        "device": _shared_device,
    }


def load_detector(
    model_card: str = AUDIOSEAL_DETECTOR_MODEL,
    device: str = AUDIOSEAL_DEVICE,
) -> Any:
    global _shared, _shared_card, _shared_device
    with _lock:
        if (
            _shared is not None
            and _shared_card == model_card
            and _shared_device == device
        ):
            logger.info(
                "AudioSeal DETECTOR already loaded model={} device={}",
                model_card,
                device,
            )
            return _shared
        from audioseal import AudioSeal

        logger.info(
            "AudioSeal DETECTOR (decoder) loading model={} device={} …",
            model_card,
            device,
        )
        det = AudioSeal.load_detector(model_card)
        det = det.to(device).eval()
        _shared = det
        _shared_card = model_card
        _shared_device = device
        logger.info(
            "AudioSeal DETECTOR (decoder) model loaded model={} device={}",
            model_card,
            device,
        )
        return det


def detect_window(
    samples: np.ndarray,
    *,
    sample_rate: int,
    model_card: str = AUDIOSEAL_DETECTOR_MODEL,
    device: str = AUDIOSEAL_DEVICE,
) -> tuple[float, list[int], float]:
    import torch

    det = load_detector(model_card, device)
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
