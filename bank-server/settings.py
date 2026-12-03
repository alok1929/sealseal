"""Bank-server environment."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(_ROOT / ".env")
load_dotenv()

MONGO_URI = os.environ.get("MONGO_URI", "mongodb://127.0.0.1:27017")
MONGO_DB = os.environ.get("MONGO_DB", "kavach")
REGISTRY_TAU = float(os.environ.get("REGISTRY_TAU", "0.5"))
# G.711 often flips a few payload bits; allow small Hamming distance on a live session.
REGISTRY_MAX_HAMMING = int(os.environ.get("REGISTRY_MAX_HAMMING", "3"))
# 16-bit payload model (streaming public card does not recover a fixed identity).
AUDIOSEAL_MODEL = os.environ.get("AUDIOSEAL_MODEL", "audioseal_wm_16bits")
AUDIOSEAL_DEVICE = os.environ.get("AUDIOSEAL_DEVICE", "cpu")
AUDIOSEAL_ALPHA = float(os.environ.get("AUDIOSEAL_ALPHA", "1.0"))
TELEPHONY_MEDIA_URL = (
    os.environ.get("TELEPHONY_MEDIA_URL") or "ws://127.0.0.1:8782/v1/media"
).rstrip("/")
DEFAULT_TELEPHONY_PATH = os.environ.get("TELEPHONY_PATH", "identity")
BANK_ID = os.environ.get("BANK_ID", "hdfc-card-alert")
BANK_NAME = os.environ.get("BANK_NAME", "HDFC Bank")
BANK_AGENT = os.environ.get("BANK_AGENT", "card-alert")
BANK_PORT = int(os.environ.get("BANK_PORT", "8781"))
