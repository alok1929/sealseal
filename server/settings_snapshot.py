"""Write logs/audioseal/settings.json on startup."""

from __future__ import annotations

import os

from audioseal_settings import AudioSealSettings
from diagnostics import write_settings_snapshot


def capture_settings(*, model_warmed: bool) -> None:
    settings = AudioSealSettings.from_env()
    device = settings.device
    gpu_name = "cpu"
    torch_version = None
    try:
        import torch

        torch_version = torch.__version__
        if device.startswith("cuda") and torch.cuda.is_available():
            gpu_name = torch.cuda.get_device_name(0)
    except Exception:
        pass

    snapshot = {
        "alpha": settings.alpha,
        "block_samples": 320,
        "model": settings.model_card,
        "detector_model": settings.detector_model_card,
        "device": device,
        "gpu_name": gpu_name,
        "model_warmed_at_startup": model_warmed,
        "torch_version": torch_version,
        "AUDIOSEAL_ENABLED": settings.enabled,
        "AUDIOSEAL_MODEL": settings.model_card,
        "AUDIOSEAL_DETECTOR_MODEL": settings.detector_model_card,
        "AUDIOSEAL_DEVICE": device,
        "AUDIOSEAL_ALPHA": str(settings.alpha),
        "AUDIOSEAL_DUMP_WAV": os.environ.get("AUDIOSEAL_DUMP_WAV", ""),
        "AUDIOSEAL_LOG_EACH_CHUNK": os.environ.get("AUDIOSEAL_LOG_EACH_CHUNK", ""),
    }
    write_settings_snapshot(snapshot)