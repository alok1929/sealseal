"""Environment-backed AudioSeal toggles."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env_bool(key: str, default: bool) -> bool:
    raw = os.environ.get(key, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class AudioSealSettings:
    enabled: bool
    model_card: str
    detector_model_card: str
    device: str
    alpha: float

    @classmethod
    def from_env(cls) -> AudioSealSettings:
        return cls(
            enabled=_env_bool("AUDIOSEAL_ENABLED", True),
            model_card=os.environ.get("AUDIOSEAL_MODEL", "audioseal_wm_streaming"),
            detector_model_card=os.environ.get(
                "AUDIOSEAL_DETECTOR_MODEL", "audioseal_detector_16bits"
            ),
            device=os.environ.get("AUDIOSEAL_DEVICE", "cpu"),
            alpha=float(os.environ.get("AUDIOSEAL_ALPHA", "1.0")),
        )