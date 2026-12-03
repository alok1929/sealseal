"""Simulated Indian PSTN path: 16 kHz → 8 kHz → G.711 A-law → 16 kHz."""

from __future__ import annotations

import audioop

import numpy as np


def pcm16_bytes_to_float(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def float_to_pcm16_bytes(samples: np.ndarray) -> bytes:
    clipped = np.clip(samples, -1.0, 1.0)
    return (clipped * 32767.0).astype(np.int16).tobytes()


def g711_alaw_roundtrip(pcm16_le: bytes, *, sample_rate: int = 16000) -> bytes:
    """Downsample to 8 kHz, A-law encode/decode, upsample back to sample_rate."""
    if not pcm16_le:
        return b""
    if sample_rate == 8000:
        alaw = audioop.lin2alaw(pcm16_le, 2)
        return audioop.alaw2lin(alaw, 2)

    # audioop.ratecv: (fragment, width, nchannels, inrate, outrate, state)
    narrow, _ = audioop.ratecv(pcm16_le, 2, 1, sample_rate, 8000, None)
    alaw = audioop.lin2alaw(narrow, 2)
    decoded = audioop.alaw2lin(alaw, 2)
    wide, _ = audioop.ratecv(decoded, 2, 1, 8000, sample_rate, None)

    # ratecv can change length by a few samples; pad/trim to original frame length.
    target = len(pcm16_le)
    if len(wide) < target:
        wide = wide + b"\x00" * (target - len(wide))
    elif len(wide) > target:
        wide = wide[:target]
    return wide


def apply_path(pcm16_le: bytes, *, path: str, sample_rate: int = 16000) -> bytes:
    if path in ("identity", "none", "passthrough"):
        return pcm16_le
    if path in ("g711_alaw", "g711", "alaw"):
        return g711_alaw_roundtrip(pcm16_le, sample_rate=sample_rate)
    raise ValueError(f"unknown telephony path: {path}")
