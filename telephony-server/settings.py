"""Telephony-server environment."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(_ROOT / ".env")
load_dotenv()

REGISTRY_BASE_URL = (
    os.environ.get("REGISTRY_BASE_URL") or "http://127.0.0.1:8781"
).rstrip("/")
AUDIOSEAL_DETECTOR_MODEL = os.environ.get(
    "AUDIOSEAL_DETECTOR_MODEL", "audioseal_detector_16bits"
)
AUDIOSEAL_DEVICE = os.environ.get("AUDIOSEAL_DEVICE", "cpu")
DETECT_WINDOW_SAMPLES = int(os.environ.get("DETECT_WINDOW_SAMPLES", "16000"))
DETECT_THRESHOLD = float(os.environ.get("DETECT_THRESHOLD", "0.5"))
# identity = reliable POC demo; g711_alaw = Indian PSTN stress path (often needs Hamming slack).
DEFAULT_PATH = os.environ.get("TELEPHONY_PATH", "identity")
TELEPHONY_PORT = int(os.environ.get("TELEPHONY_PORT", "8782"))
